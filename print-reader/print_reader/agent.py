"""For another program or AI: task in, checked result out. See AGENT.md.

python -m print_reader.agent start  task.json
python -m print_reader.agent look   OUT SHEET X0 Y0 X1 Y1
python -m print_reader.agent finish OUT findings.json
"""
import argparse
import contextlib
import hashlib
import json
import math
import re
import sys
from pathlib import Path

import pymupdf

from . import cli, report, sheet as S
from .words import inches

TASK = {"id", "pdf", "request", "sheets", "settings", "material_list", "answers", "out", "only"}
FINDINGS = {"counts", "sizes", "traces", "skip", "verticals", "settled", "ask", "cannot_check"}
MAX_PIXELS = 1568


class Bad(Exception):
    """Something in the task or findings that has to be fixed by whoever wrote it."""


def _load(path, known, what):
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Bad(f"Cannot read {what} {path}: {e}")
    if not isinstance(d, dict):
        raise Bad(f"{what} must be a JSON object")
    if set(d) - known:
        raise Bad(f"{what} has names this tool does not know: {', '.join(sorted(set(d) - known))}. It knows: {', '.join(sorted(known))}")
    return d


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _size(v, where):
    """'3/4', '1-1/2' or '2 x 3/4' with or without inch marks. None stays None."""
    if v is None:
        return None
    s = str(v).replace('"', "").replace(" ", "").lower()
    try:
        assert all(inches(p) > 0 for p in s.split("x"))
    except (AssertionError, ValueError, ZeroDivisionError):
        raise Bad(f"{where}: size \"{v}\" should look like 3/4, 1-1/2 or 2x3/4")
    return s


def _qid(sheet, text):
    return "Q" + hashlib.sha1(f"{sheet}|{text}".encode()).hexdigest()[:8]


def _write(path, d):
    path.write_text(json.dumps(d, indent=1), encoding="utf-8")


def read_task(path):
    path = Path(path).resolve()
    t = _load(path, TASK, "task")
    for k in ("id", "pdf"):
        if not isinstance(t.get(k), str) or not t[k]:
            raise Bad(f"task needs \"{k}\"")
    t["pdf"] = str((path.parent / t["pdf"]).resolve())
    t["out"] = str((path.parent / (t.get("out") or path.stem + "-takeoff")).resolve())
    for k, kind in (("sheets", list), ("material_list", list), ("answers", dict), ("settings", dict)):
        if not isinstance(t.setdefault(k, kind()), kind):
            raise Bad(f"task \"{k}\" must be a {'list' if kind is list else 'JSON object'}")
    if t.setdefault("only", None) not in (None, "counts"):
        raise Bad("task \"only\" can be \"counts\", or left out")
    if t["only"] and any(isinstance(m, dict) and m.get("unit") == "ft" for m in t["material_list"]):
        raise Bad("This task is only counts, but the material list has lines in ft")
    seen = set()
    for i, m in enumerate(t["material_list"], 1):
        if not isinstance(m, dict) or not m.get("item") or m.get("line") is None or not _num(m.get("qty")) or m.get("unit") not in ("ea", "ft"):
            raise Bad(f"material_list entry {i} needs line, item, qty (a number) and unit (ea or ft)")
        m["line"] = str(m["line"])
        if m["line"] in seen:
            raise Bad(f"material_list line {m['line']} is there twice")
        seen.add(m["line"])
        m["size"] = _size(m.get("size"), f"material_list line {m['line']}")
    return t


def start(task_path):
    t = read_task(task_path)
    out = Path(t["out"])
    out.mkdir(parents=True, exist_ok=True)
    _write(out / "given-settings.json", t["settings"])
    args = [t["pdf"], "-o", str(out), "--settings", str(out / "given-settings.json")]
    if t["sheets"]:
        args += ["--sheets", ",".join(map(str, t["sheets"]))]
    try:
        with contextlib.redirect_stdout(sys.stderr):      # stdout is only for the answer
            cli.main(args)
    except SystemExit as e:
        if e.code not in (None, 0):
            raise Bad(str(e.code))
    _write(out / "task.json", t)
    return build(out, {})


def _sheet(d, name, read=False):
    """Any page can be looked at and cited. Only sheets read in detail can be measured."""
    every = d["sheets"] + ([] if read else d["other_sheets"])
    hit = [s for s in every if s["number"].upper() == str(name).upper()] or [s for s in every if str(s["index"] + 1) == str(name)]
    if len(hit) != 1:
        raise Bad(f"Sheet \"{name}\" {'is in the set twice, use its page number' if hit else 'was not read in detail' if read else 'is not in this PDF'}. "
                  f"Choose from: {', '.join(s['number'] + ' (page ' + str(s['index'] + 1) + ')' for s in every)}")
    return hit[0]


def _box(d, f, where, read=False):
    """Every claim has to say where on the prints it was seen."""
    b = f.get("box")
    s = _sheet(d, f.get("sheet"), read)
    if not isinstance(b, list) or len(b) != 4 or not all(map(_num, b)) or not (0 <= b[0] < b[2] <= s["w"] + 1 and 0 <= b[1] < b[3] <= s["h"] + 1):
        raise Bad(f"{where}: needs \"box\" [left, top, right, bottom] in points on sheet {s['number']} ({s['w']:.0f} x {s['h']:.0f})")
    return s


def _near(p, path):
    """Distance from a point to a traced path, in points."""
    best = math.inf
    for (x0, y0), (x1, y1) in zip(path, path[1:]):
        L = (x1 - x0) ** 2 + (y1 - y0) ** 2
        t = 0 if not L else min(1, max(0, ((p[0] - x0) * (x1 - x0) + (p[1] - y0) * (y1 - y0)) / L))
        best = min(best, math.hypot(p[0] - x0 - t * (x1 - x0), p[1] - y0 - t * (y1 - y0)))
    return best


def _covered(run, path):
    """Share of a run's length that a traced path lies on."""
    pts = [((a * (9 - i) + c * i) / 9, (b * (9 - i) + e * i) / 9, math.hypot(c - a, e - b)) for a, b, c, e in run["segs"] for i in range(10)]
    total = sum(w for *_, w in pts)
    return sum(w for x, y, w in pts if _near((x, y), path) < 4) / total if total else 0


def _trace(s, path, where):
    """Length of a path on a plan. The tool measures; the caller never supplies feet."""
    if not isinstance(path, list) or len(path) < 2 or not all(isinstance(p, list) and len(p) == 2 and all(map(_num, p)) for p in path):
        raise Bad(f"{where}: needs \"path\", a list of [x, y] points")
    if not all(0 <= x <= s["w"] + 1 and 0 <= y <= s["h"] + 1 for x, y in path):
        raise Bad(f"{where}: the path leaves sheet {s['number']}")
    vs = [S.View(v["title"], v.get("feet_per_inch"), *v["at"], v["measure"]) for v in s["views"]]
    on = {id(v): v for v in (S.view_for(vs, x, y) for x, y in path) if v}
    if len(on) != 1:
        raise Bad(f"{where}: the path must stay inside one view of sheet {s['number']}")
    v = next(iter(on.values()))
    check = next(o["check"] for o in s["views"] if o["at"] == [v.x, v.y])
    if not v.measure or not v.scale or check == "MISMATCH" or S.NOT_TO_MEASURE.search(v.title):
        raise Bad(f"{where}: \"{v.title or s['number']}\" cannot be measured (isometric, detail, or no trusted scale). "
                  "Trace it on a scaled plan and enter heights under \"verticals\".")
    return sum(math.dist(a, b) for a, b in zip(path, path[1:])) / 72 * v.scale


def build(out, f):
    out = Path(out)
    try:
        t, d = json.loads((out / "task.json").read_text(encoding="utf-8")), json.loads((out / "data.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Bad(f"{out} is not a folder made by \"start\": {e}")
    for k in FINDINGS:
        kind = dict if k == "settled" else list
        if not isinstance(f.setdefault(k, kind()), kind) or (kind is list and not all(isinstance(e, dict) for e in f[k])):
            raise Bad(f"findings \"{k}\" must be a {'JSON object' if kind is dict else 'list of JSON objects'}")
    listed = {m["line"]: m for m in t["material_list"]}
    runs = {(s["index"], r["id"]): r for s in d["sheets"] for r in s["runs"]}
    ids = {}
    for k in runs:
        ids.setdefault(k[1], []).append(k)
    Q, assumed = [], []

    def ask(sheet, text, who, why="", live=False):
        i = _qid(sheet, text)
        if i in t["answers"]:                 # a live one stays open until the answer has been put to use
            who = "agent" if live else "answered"
        Q.append({"id": i, "sheet": sheet, "question": text, "why": why, "for": who, "answer": t["answers"].get(i)})

    def line(e, where, unit):
        n = e.get("line")
        if n is None:
            return None
        if str(n) not in listed:
            raise Bad(f"{where}: there is no line {n} on the material list")
        if listed[str(n)]["unit"] != unit:
            raise Bad(f"{where}: line {n} is in {listed[str(n)]['unit']}, not {unit}")
        return str(n)

    def basis(e, where, ok):
        if e.get("basis") not in ok:
            raise Bad(f"{where}: \"basis\" must be one of: {', '.join(ok)}")
        if e["basis"] == "assumed":
            if not e.get("why"):
                raise Bad(f"{where}: an assumption needs \"why\"")
            assumed.append({"what": where, "why": e["why"]})
        return e["basis"]

    def run_ids(names, where):
        if not isinstance(names, list):
            raise Bad(f"{where}: run ids must be a list")
        for n in names:
            if len(ids.get(n, [])) != 1:
                raise Bad(f"{where}: {'two sheets share' if n in ids else 'there is no'} run {n}")
        return [ids[n][0] for n in names]

    pipe, gone = [], {}
    for e in f["skip"]:
        if not e.get("why"):
            raise Bad("skip: every entry needs \"why\", such as the plan it repeats")
        for k in run_ids(e.get("runs"), "skip"):
            gone[k] = "skipped: " + e["why"]
    for i, e in enumerate(f["traces"], 1):
        where = f"traces entry {i}"
        s = _box(d, e, where, True)
        feet = _trace(s, e.get("path"), where)
        b = basis(e, where, ("tag", "isometric", "assumed"))
        mine = run_ids(e.get("replaces", []), where)
        for k in mine:
            if k in gone:
                raise Bad(f"{where}: run {k[1]} was already skipped or replaced")
            if k[0] != s["index"]:
                raise Bad(f"{where}: run {k[1]} is on another sheet")
            if _covered(runs[k], e["path"]) < .1:
                raise Bad(f"{where}: the path does not lie on run {k[1]}, so it cannot replace it")
        pipe.append({"system": e.get("system"), "size": _size(e.get("size"), where), "feet": feet, "sheet": s["number"], "from": "trace",
                     "id": f"trace {i}", "size_from": b, "line": line(e, where, "ft"), "stacked": e.get("stacked"), "path": e["path"], "index": s["index"], "mine": mine, "runs": len(mine)})
        if not pipe[-1]["size"] or not pipe[-1]["system"]:
            raise Bad(f"{where}: needs system and size")
    wrong = []
    for n, p in enumerate(pipe):
        for q in pipe[n + 1:]:
            if p["index"] == q["index"] and p["system"] == q["system"] and not (p["stacked"] or q["stacked"]) and max(
                    _covered({"segs": [[*g, *h] for g, h in zip(u["path"], u["path"][1:])]}, v["path"]) for u, v in ((p, q), (q, p))) > .5:
                wrong.append(f"{p['id']} and {q['id']} lie on the same {p['system']} pipe")
    # a run cut into several sizes may be shared by several traces, but nothing on it may be dropped silently
    shared = {}
    for p in pipe:
        for k in p["mine"]:
            shared.setdefault(k, []).append(p)
    for k, ps in shared.items():
        share = sum(_covered(runs[k], p["path"]) for p in ps)
        if share < .9:
            raise Bad(f"The traces that replace run {k[1]} cover only {share:.0%} of it. Trace the rest, or size it as it is.")
        gone[k] = "traced by hand"
    for k, r in runs.items():
        if k not in gone and r["confirmed"]:
            for p in pipe:
                if p["index"] == k[0] and r["system"] in (None, p["system"]) and not p["stacked"] and _covered(r, p["path"]) > .3:
                    wrong.append(f"{p['id']} lies on run {k[1]}, which would count it twice. Add it to \"replaces\"")
    if wrong:
        raise Bad("; ".join(wrong) + ". If they really are separate pipes, one above the other, give the trace \"stacked\": \"how you know\".")
    given = {}
    for i, e in enumerate(f["sizes"], 1):
        where = f"sizes entry {i}"
        _box(d, e, where)
        for k in run_ids(e.get("runs"), where):
            r = runs[k]
            if k in gone or k in given:
                raise Bad(f"{where}: run {k[1]} is already sized, skipped or replaced")
            z = _size(e.get("size"), where)
            if r["size"] and z and z != r["size"] and not e.get("why"):
                raise Bad(f"{where}: run {k[1]} is tagged {r['size']}. Changing that needs \"why\"")
            given[k] = (z, e.get("system"), basis(e, where, ("tag", "isometric", "assumed")), line(e, where, "ft"))
    for s in d["sheets"]:
        for r in s["runs"]:
            k = (s["index"], r["id"])
            if k in gone or not (r["confirmed"] or k in given):
                continue
            z, sysn, b, ln = given.get(k, (None, None, None, None))
            pipe.append({"system": sysn or r["system"], "size": z or r["size"], "feet": r["feet"], "sheet": s["number"], "from": "reader", "id": r["id"],
                         "size_from": b or ("tag" if r["size"] else None), "line": ln, "scan": s["kind"] == "scan", "existing": "xisting" in r["notes"]})
    try:
        up = report.verticals(t["settings"].get("verticals", []) + f["verticals"])
    except (ValueError, AttributeError) as e:
        raise Bad(f"verticals: {e}")
    for v, e in zip(up, t["settings"].get("verticals", []) + f["verticals"]):
        if not e.get("source"):
            raise Bad(f"vertical \"{v['what']}\" needs \"source\": the sheet or person the heights came from")
        if e.get("assumed"):
            assumed.append({"what": v["what"], "why": e.get("why") or e["source"]})
        pipe.append({"system": v["system"], "size": _size(v["size"], v["what"]), "feet": v["feet"], "sheet": "", "from": "height", "id": v["what"],
                     "size_from": "assumed" if e.get("assumed") else "entered", "line": line(e, f"vertical \"{v['what']}\"", "ft"), "existing": False})

    todo = []
    high = [v["what"] for v in up if v["feet"] is None]
    if high:
        ask("", "Heights are needed for some drops and risers.", "coordinator", "; ".join(high), live=True)
        todo.append(Q[-1]["id"])

    tot = {}
    for p in pipe:
        e = tot.setdefault((p["system"], p["size"], p.get("existing", False)), {"plan": 0., "vertical": 0., "no_length": 0, "by_sheet": {}, "evidence": [], "scan": False, "assumed": False})
        e["scan"] |= p.get("scan", False)
        e["assumed"] |= p["size_from"] == "assumed"
        e["evidence"].append(p["id"])
        if p["feet"] is None:
            e["no_length"] += 1
        elif p["from"] == "height":
            e["vertical"] += p["feet"]
        else:
            e["plan"] += p["feet"]
            e["by_sheet"][p["sheet"]] = round(e["by_sheet"].get(p["sheet"], 0) + p["feet"], 1)
    table = [{"system": a, "size": b, "existing": x, "feet": round(e["plan"] + e["vertical"], 1), "plan_feet": round(e["plan"], 1), "vertical_feet": round(e["vertical"], 1),
              "pieces_without_length": e["no_length"], "scan": e["scan"], "assumed": e["assumed"], "by_sheet": e["by_sheet"], "evidence": e["evidence"]}
             for (a, b, x), e in sorted(tot.items(), key=lambda k: (k[0][0] or "~", inches(k[0][1]) if k[0][1] else 99, k[0][2]))]

    seen = []
    for i, e in enumerate(f["counts"], 1):
        where = f"counts entry {i}"
        s = _box(d, e, where)
        if not e.get("item") or not _num(e.get("qty")) or e["qty"] < 0 or e["qty"] != int(e["qty"]):
            raise Bad(f"{where}: needs \"item\" and a whole number \"qty\"")
        seen.append({"item": e["item"], "size": _size(e.get("size"), where), "qty": int(e["qty"]), "sheet": s["number"], "box": e["box"],
                     "basis": basis(e, where, ("seen", "note", "assumed")), "line": line(e, where, "ea"), "note": e.get("note", "")})

    # the reader's own questions stay open until somebody says how each was settled
    for s, q in report.questions(d["sheets"]):
        if not re.search(r"pipe runs? ha(s|ve) no (clear size tag|system label)", q):      # "unsized" follows these live
            ask(s, q, "agent")
    bare = sum(e["feet"] for e in table if not e["size"] or not e["system"])
    if bare:
        ask("", "Some pipe has no size or system.", "agent", f"{bare:.0f} ft, listed under \"unsized\". Size it, trace it, skip it, or ask the coordinator.", live=True)
        todo.append(Q[-1]["id"])
    flat = sum(p["feet"] is None and p["from"] != "height" for p in pipe)
    if flat:
        ask("", "Some pipe on a plan has no length.", "agent", f"{flat} runs. Put the scale in the task settings and start again, skip them, or ask the coordinator.", live=True)
        todo.append(Q[-1]["id"])
    known = {q["id"]: q for q in Q}
    for i, how in f["settled"].items():
        if i not in known:
            raise Bad(f"settled: there is no question {i}")
        if not isinstance(how, str) or not how.strip():
            raise Bad(f"settled: say how {i} was settled")
        if i in todo:
            raise Bad(f"settled: {i} closes by itself once this is dealt with: {known[i]['why']}")
        if known[i]["for"] == "coordinator":
            raise Bad(f"settled: {i} is for the coordinator. Enter the height, or leave it open.")
        known[i].update({"for": "settled", "answer": how})
    for e in f["ask"]:
        if e.get("about"):
            if e["about"] not in known:
                raise Bad(f"ask: there is no question {e['about']}")
            q = known[e["about"]]
            if q["for"] == "agent" and not q["answer"]:
                q.update({"for": "coordinator", "why": e.get("why") or q["why"]})
        elif e.get("question"):
            ask(e.get("sheet", ""), e["question"], "coordinator", e.get("why", ""))
        else:
            raise Bad("ask: every entry needs \"question\", or \"about\" with the id of an open one")
    unsized = []
    used = {(p["sheet"], p["id"]) for p in pipe if p["from"] == "reader" and p["size"] and p["system"]}
    for s in d["sheets"]:
        for r in s["runs"]:
            if (s["index"], r["id"]) in gone or (s["number"], r["id"]) in used:
                continue
            xs, ys = [v for g in r["segs"] for v in g[::2]], [v for g in r["segs"] for v in g[1::2]]
            unsized.append({"run": r["id"], "sheet": s["number"], "page": s["index"] + 1, "in_totals": r["confirmed"] or (s["index"], r["id"]) in given,
                            "system": r["system"], "size": r["size"], "feet": r["feet"], "box": [min(xs), min(ys), max(xs), max(ys)],
                            "hint_drawn_like": r["drawn"], "hint_joined_to": r["joined"]})
    unsized.sort(key=lambda u: -(u["feet"] or 0))
    missing = {}
    for e in table:
        if not e["size"] or not e["system"]:
            missing[e["system"]] = missing.get(e["system"], 0) + e["feet"]
    cannot = {}
    for e in f["cannot_check"]:
        if not isinstance(e.get("lines"), list) or not e.get("why"):
            raise Bad("cannot_check: every entry needs \"lines\" (a list) and \"why\"")
        for n in e["lines"]:
            if str(n) not in listed:
                raise Bad(f"cannot_check: there is no line {n} on the material list")
            cannot[str(n)] = e["why"]
    compared = compare(listed.values(), pipe, seen, missing, cannot)
    if t.get("only") == "counts":             # nobody asked about pipe, so pipe cannot hold the task open
        for q in Q:
            if q["for"] == "agent":
                q["for"] = "outside the task"
    result = {"task": t["id"], "status": "", "pipe": table, "counts": seen,
              "tags_on_plans": [{"tag": n, "size": z or None, "qty": e["plan"], "by_sheet": e["sheets"]} for (n, z), e in report.counts(d["sheets"]) if e["plan"]],
              "unsized": unsized,
              "compared": compared, "assumptions": assumed, "left_out": [{"run": k[1], "why": v} for k, v in gone.items()], "questions": Q}
    open_ = {q["for"] for q in Q}
    result["status"] = "needs_review" if "agent" in open_ or any(c["result"] == "not checked" for c in compared) else \
                       "needs_answers" if "coordinator" in open_ else "complete"
    _write(out / "result.json", result)
    return result


def compare(listed, pipe, seen, missing, cannot):
    out = []
    listed = list(listed)
    for m in listed:
        note, wait = "", False
        if m["unit"] == "ea":
            mine = [c for c in seen if c["line"] == m["line"]]
            got = sum(c["qty"] for c in mine)
        else:
            mine = [p for p in pipe if p["line"] == m["line"]]
            twins = [o for o in listed if o["unit"] == "ft" and (o.get("system"), o["size"]) == (m.get("system"), m["size"])]
            if m.get("system") and m["size"]:
                loose = [p for p in pipe if not p["line"] and not p.get("existing") and (p["system"], p["size"]) == (m["system"], m["size"])]
                if len(twins) == 1:
                    mine += loose
                elif loose:
                    mine, note = [], "Lines share this system and size. Give each run, trace and vertical its \"line\"."
            if any(p["feet"] is None for p in mine):
                wait, note = True, "Some of this pipe has no length yet. \"prints\" is only what is known so far."
            got = round(sum(p["feet"] or 0 for p in mine), 1)
            loose = sum(v for k, v in missing.items() if k in (None, m.get("system")))
            if mine and loose and not wait:
                note = f"{loose:.0f} ft of unsized or unnamed pipe is not in this and could belong here."
        r = {"line": m["line"], "item": m["item"], "size": m["size"], "unit": m["unit"], "listed": m["qty"], "prints": got if mine else None,
             "difference": round(m["qty"] - got, 1) if mine and not wait else None, "result": "waiting" if wait else "not checked", "note": note}
        if not mine and m["line"] in cannot:
            r["result"], r["note"] = "cannot check", cannot[m["line"]]
        if mine and not wait:
            r["assumed"] = round(sum((p["qty"] if m["unit"] == "ea" else p["feet"]) for p in mine if "assumed" in (p.get("size_from"), p.get("basis"))), 1)
            r["result"] = "short" if m["qty"] < got else "match" if m["qty"] == got else "over"
        out.append(r)
    return out


def look(out, sheet, box, to=None):
    """A zoomed picture with a ruler in points, so what is seen can be given a box."""
    out = Path(out)
    try:
        t, d = json.loads((out / "task.json").read_text(encoding="utf-8")), json.loads((out / "data.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Bad(f"{out} is not a folder made by \"start\": {e}")
    s = _sheet(d, sheet)
    if not all(map(_num, box)):
        raise Bad("look: the box must be four numbers")
    box = [max(0, box[0]), max(0, box[1]), min(s["w"], box[2]), min(s["h"], box[3])]        # past the edge just means the edge
    _box(d, {"sheet": sheet, "box": box}, "look")
    x0, y0, x1, y1 = box
    m = 34
    z = min((MAX_PIXELS - 2 * m) / max(x1 - x0, y1 - y0), 12)
    pix = pymupdf.open(t["pdf"])[s["index"]].get_pixmap(matrix=pymupdf.Matrix(z, z), clip=pymupdf.Rect(box), alpha=False)
    doc = pymupdf.open()
    pg = doc.new_page(width=(x1 - x0) * z + 2 * m, height=(y1 - y0) * z + 2 * m)
    pg.insert_image(pymupdf.Rect(m, m, m + (x1 - x0) * z, m + (y1 - y0) * z), pixmap=pix)
    step = next((q for q in (1, 2, 5, 10, 20, 50, 100, 200, 500) if q * z >= 70), 500)
    for v in range(math.ceil(x0 / step) * step, int(x1) + 1, step):
        x = m + (v - x0) * z
        pg.draw_line((x, m - 6), (x, m)), pg.insert_text((x - 10, m - 9), str(v), fontsize=11)
    for v in range(math.ceil(y0 / step) * step, int(y1) + 1, step):
        y = m + (v - y0) * z
        pg.draw_line((m - 6, y), (m, y)), pg.insert_text((1, y + 4), str(v), fontsize=11)
    to = Path(to) if to else out / "looks" / f"p{s['index'] + 1}_{'_'.join(f'{v:.0f}' for v in box)}.png"
    to.parent.mkdir(parents=True, exist_ok=True)
    pg.get_pixmap(alpha=False).save(to)
    return {"picture": str(to), "sheet": s["number"], "sheet_size": [s["w"], s["h"]], "box": box, "pixels_per_point": round(z, 3), "margin": m}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="print_reader.agent", description="Takeoff for another program or AI. See AGENT.md.")
    sub = ap.add_subparsers(dest="do", required=True)
    sub.add_parser("start", help="read the prints for a task").add_argument("task")
    p = sub.add_parser("look", help="zoom in on part of a sheet")
    p.add_argument("out"), p.add_argument("sheet"), p.add_argument("box", nargs=4, type=float), p.add_argument("--to")
    p = sub.add_parser("finish", help="check findings and write result.json")
    p.add_argument("out"), p.add_argument("findings")
    a = ap.parse_args(argv)
    try:
        if a.do == "look":
            say = look(a.out, a.sheet, a.box, a.to)
        else:
            r = start(a.task) if a.do == "start" else build(a.out, _load(a.findings, FINDINGS, "findings"))
            out = json.loads(Path(a.task).read_text(encoding="utf-8")).get("out") or Path(a.task).stem + "-takeoff" if a.do == "start" else a.out
            out = (Path(a.task).resolve().parent / out).resolve() if a.do == "start" else Path(out).resolve()
            say = {"status": r["status"], "result": str(out / "result.json"), "open_questions": sum(q["for"] in ("agent", "coordinator") for q in r["questions"])}
    except Bad as e:
        print(json.dumps({"status": "failed", "error": str(e)}))
        sys.exit(1)
    print(json.dumps(say))


if __name__ == "__main__":
    main()
