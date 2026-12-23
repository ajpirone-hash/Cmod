"""Write the workbook, the marked-up PDF, and the summary for Claude to read."""
import json
import re

import pymupdf
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .words import inches

COLORS = {"Cold water": (0, .35, 1), "Hot water": (.9, .1, .1), "Hot water return": (1, .5, 0), "Sanitary waste": (.1, .55, .1),
          "Vent": (.6, .2, .8), "Gas": (.8, .65, 0), "Storm": (0, .6, .6), "Not labeled": (1, 0, .8), "Counted items": (0, .7, .3), "Unconfirmed": (.45, .45, .45)}
SPARE = [(.4, .4, 1), (.7, .3, .1), (.3, .6, .4), (.6, .1, .4)]
NL = "not labeled"


def _size_key(s):
    return inches(s) if s and not s.startswith(NL) else 999


def summary(sheets):
    """LF by system and size; sheets stay separate so repeats can be spotted."""
    tot = {}
    for s in sheets:
        for r in s["runs"]:
            if not r["confirmed"]:
                continue
            k = ((r["system"] or NL) + (" (existing)" if "xisting" in r["notes"] else "") + (" (scan, check by hand)" if s["kind"] == "scan" else ""), r["size"] or (f"{NL}, drawn like {r['drawn']}\"" if r["drawn"] and r.get("proven") else f"{NL}, joined to {r['joined']}\"" if r.get("joined") else NL))
            e = tot.setdefault(k, {"feet": 0.0, "runs": 0, "no_len": 0, "sheets": {}})
            e["runs"] += 1
            if r["feet"] is None:
                e["no_len"] += 1
            else:
                e["feet"] += r["feet"]
                e["sheets"][s["number"]] = e["sheets"].get(s["number"], 0) + r["feet"]
    return sorted(tot.items(), key=lambda k: (k[0][0].startswith(NL), k[0][0], _size_key(k[0][1])))


def counts(sheets):
    tot = {}
    for s in sheets:
        for i in s["items"]:
            e = tot.setdefault((i["name"], i["size"] or ""), {"plan": 0, "other": 0, "sheets": {}, "mult": False, "ocr": False})
            n = i["mult"] or 1
            e["plan" if i["plan"] else "other"] += n
            e["mult"] |= bool(i["mult"])
            e["ocr"] |= i["src"] == "ocr"
            if i["plan"]:
                e["sheets"][s["number"]] = e["sheets"].get(s["number"], 0) + n
    return sorted(tot.items())


def _where(d, unit=""):
    return ", ".join(f"{k}: {v:.0f}{unit}" for k, v in d.items())


def questions(sheets):
    out = [(s["number"], q) for s in sheets for q in s["questions"]]
    seen = {}
    for s in sheets:
        if s["runs"]:
            for v in s["views"]:
                if v["measure"] and re.search(r"ENLARGED|PARTIAL|PART PLAN", v["title"], re.I):
                    out.append((s["number"], f"\"{v['title']}\" is an enlarged plan. Its pipe may also be drawn on the floor plan, so check it is not counted twice."))
        seen.setdefault(s["number"], []).append(s["index"] + 1)
    for n, p in seen.items():
        if len(p) > 1:
            out.append((n, f"This sheet number appears on pages {p}. If one is a revision, keep only the latest."))
    return out


def _safe_cell(v):
    # text from a drawing must never be run as a spreadsheet formula
    if isinstance(v, str):
        v = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", v)
    return "'" + v if isinstance(v, str) and v[:1] in "=+@" else v


def _sheet(wb, name, head, rows, widths):
    ws = wb.create_sheet(name)
    ws.append(head)
    for r in rows:
        ws.append([_safe_cell(v) for v in r])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3A5F")
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
            if str(c.value).startswith(NL):
                c.fill = PatternFill("solid", fgColor="FFE0F5")
            elif c.value == "MISMATCH":
                c.fill = PatternFill("solid", fgColor="FF9999")
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    return ws


def verticals(given):
    """Drops and risers from heights somebody entered. A missing height gives no length, never a guess."""
    out = []
    for i, v in enumerate(given, 1):
        if not isinstance(v, dict) or not v.get("what"):
            raise ValueError(f"vertical number {i} needs a \"what\", such as \"drop to HB-1\"")
        a, b = v.get("from"), v.get("to")
        for h in (a, b):
            if h is not None and (isinstance(h, bool) or not isinstance(h, (int, float))):
                raise ValueError(f"heights for \"{v['what']}\" must be plain numbers in feet, or null when not known")
        out.append({"what": v["what"], "system": v.get("system"), "size": v.get("size"), "from": a, "to": b,
                    "feet": None if a is None or b is None else round(abs(a - b), 2), "source": v.get("source", "")})
    return out


def workbook(sheets, every, path, given=()):
    wb = Workbook()
    wb.remove(wb.active)
    _sheet(wb, "Summary", ["System", "Size", "Feet on plan", "Runs", "Runs with no length", "By sheet (ft)"],
           [[a, b if b.startswith(NL) else f'{b}"', round(e["feet"], 1), e["runs"], e["no_len"] or None, _where(e["sheets"])] for (a, b), e in summary(sheets)],
           [22, 14, 14, 8, 12, 70])
    _sheet(wb, "Questions", ["Sheet", "Question", "Your answer"], [[a, b, None] for a, b in questions(sheets)], [12, 100, 40])
    _sheet(wb, "Counts", ["Tag", "Size", "Count on plans", "Also on risers/details", "By sheet", "Check"],
           [[n, f'{z}"' if z else None, e["plan"], e["other"] or None, _where(e["sheets"]),
             "; ".join(x for x in ("uses a (2)-style multiplier" if e["mult"] else "", "read by OCR" if e["ocr"] else "") if x)]
            for (n, z), e in counts(sheets)], [14, 10, 15, 20, 50, 30])
    sym = {}
    for s in sheets:
        for i in s["symbols"]:
            sym.setdefault(i["name"], {}).setdefault(s["number"], []).append(i["match"])
    if sym:
        _sheet(wb, "Symbols", ["Symbol", "Count", "By sheet", "Weakest match"],
               [[n, sum(map(len, d.values())), _where({k: len(v) for k, v in d.items()}), min(min(v) for v in d.values())] for n, d in sym.items()],
               [24, 10, 50, 14])
    _sheet(wb, "Pipe runs", ["Run", "In totals", "Sheet", "View", "System", "System from", "Size", "Size from", "Feet", "Line type", "Drawn width about", "Notes", "Line"],
           [[r["id"], "yes" if r["confirmed"] else "no", s["number"], r["view"], r["system"] or NL, r["system_src"], f'{r["size"]}"' if r["size"] else NL, r["size_src"], r["feet"],
             r["dash"], f'{r["drawn"]}"' if r["drawn"] else None, r["notes"], r["line"]] for s in sheets for r in s["runs"]],
           [12, 9, 10, 30, 18, 20, 12, 18, 9, 12, 12, 50, 36])
    _sheet(wb, "Risers", ["Sheet", "View", "Callout", "Size", "System", "Height (you fill in)", "On a plan?"],
           [[s["number"], r["view"], r["text"], r["size"], r["system"], None, "yes" if r["plan"] else "no"] for s in sheets for r in s["risers"]],
           [10, 30, 45, 14, 18, 14, 12])
    if given:
        _sheet(wb, "Drops and risers", ["What", "System", "Size", "From (ft)", "To (ft)", "Feet", "Where the heights came from"],
               [[v["what"], v["system"], f'{v["size"]}"' if v["size"] else NL, v["from"], v["to"], "height needed" if v["feet"] is None else v["feet"], v["source"]]
                for v in verticals(given)], [34, 16, 12, 11, 11, 15, 80])
    _sheet(wb, "Sheets", ["PDF page", "Sheet", "Title", "Type", "Read in detail", "View", "Scale", "Scale check", "Detail", "Notes"],
           [[s["index"] + 1, s["number"], s["title"], s["kind"], "yes" if s["detail"] else "no", v.get("title"), v.get("scale"), v.get("check"),
             v.get("detail"), " ".join(s["notes"])] for s in every for v in (s["views"] or [{}])], [9, 12, 45, 12, 10, 40, 16, 16, 45, 60])
    _sheet(wb, "Linework", ["Sheet", "Line (layer | width | color)", "Treated as pipe", "Size tags beside it", "Long lines", "Inches on paper"],
           [[s["number"], l["line"], "yes" if l["pipe"] else "no", l["tags"], l["long"], l["inches"]]
            for s in sheets for l in sorted(s["lines"], key=lambda l: (-l["pipe"], -l["tags"]))], [10, 50, 14, 18, 12, 14])
    used = set(wb.sheetnames)
    for s in sheets:
        for t in s["tables"]:
            base = re.sub(r"[\[\]:*?/\\']", " ", f"{s['number']} {t['name'] or 'table'}")[:28].strip()
            n, k = base, 2
            while n.lower() in {u.lower() for u in used}:
                n, k = f"{base[:26]} {k}", k + 1
            used.add(n)
            ws = wb.create_sheet(n)
            for r in t["cells"]:
                ws.append([_safe_cell(c) for c in r])
            for i in range(1, len(t["cells"][0]) + 1):
                ws.column_dimensions[get_column_letter(i)].width = 22
    wb.save(path)


def markup(pdf, sheets, path):
    """Draw every counted thing on a COPY. Each system is its own layer."""
    doc = pymupdf.open(pdf)
    doc.select([s["index"] for s in sheets])
    def group(r):
        return (r["system"] or "Not labeled") if r["confirmed"] else "Unconfirmed"
    names = sorted({group(r) for s in sheets for r in s["runs"]})
    spare = iter(SPARE * 5)
    colors = {n: COLORS.get(n) or next(spare) for n in names + ["Counted items"]}
    layer = {n: doc.add_ocg(n, on=True) for n in names + ["Counted items"]}
    for pno, s in enumerate(sheets):
        pg = doc[pno]
        pg.clean_contents()
        m = pg.derotation_matrix
        groups = {}
        for r in s["runs"]:
            groups.setdefault((group(r), bool(r["size"])), []).append(r)
        for (n, sized), rs in groups.items():
            sh = pg.new_shape()
            for r in rs:
                for a, b, c, d in r["segs"]:
                    sh.draw_line(pymupdf.Point(a, b) * m, pymupdf.Point(c, d) * m)
            sh.finish(color=colors[n], width=1.5 if n == "Unconfirmed" else 4.5, stroke_opacity=.45, dashes=None if sized else "[7 5] 0", closePath=False, oc=layer[n])
            for r in rs:
                a, b, c, d = max(r["segs"], key=lambda q: abs(q[2] - q[0]) + abs(q[3] - q[1]))
                if abs(c - a) + abs(d - b) > 12 and r["confirmed"]:
                    sh.insert_text(pymupdf.Point((a + c) / 2 + 2, (b + d) / 2 - 2) * m, r["id"].rsplit("-", 1)[1], fontsize=5,
                                   color=colors[n], rotate=pg.rotation, oc=layer[n])
            sh.commit()
        things = [i for i in s["items"] if i["plan"]] + s["symbols"]
        if things:
            sh = pg.new_shape()
            for i in things:
                r = pymupdf.Rect(i["x0"] - 2, i["y0"] - 2, i["x1"] + 2, i["y1"] + 2) * m
                r.normalize()
                sh.draw_rect(r)
            sh.finish(color=colors["Counted items"], fill=colors["Counted items"], fill_opacity=.25, width=1, oc=layer["Counted items"])
            sh.commit()
    doc.save(path, garbage=1, deflate=True)
    return colors


def start_here(sheets, every, path, files, given=()):
    L = ["# Print reader results", "",
         "Read this first. It is a starting point for a takeoff, not a finished one. Lengths are flat pipe on plans only: no risers, no waste, no fittings.",
         "\"not labeled\" means no clear tag was found. Do not fill those in by guessing.", "", "## Files", ""]
    L += [f"- `{a}`: {b}" for a, b in files]
    L += ["", "## Sheets", "", "| Page | Sheet | Title | Type | Read in detail | Scale and check |", "|---|---|---|---|---|---|"]
    for s in every:
        v = "; ".join(f"{v['title'] or 'view'}: {v['scale']} ({v['check']})" for v in s["views"][:6])
        L.append(f"| {s['index'] + 1} | {s['number']} | {s['title']} | {s['kind']} | {'yes' if s['detail'] else 'no'} | {v} |".replace("\n", " "))
    L += ["", "## Pipe on plans", "", "| System | Size | Feet | Runs | By sheet |", "|---|---|---|---|---|"]
    for (a, b), e in summary(sheets):
        L.append(f"| {a} | {b if b.startswith(NL) else b + chr(34)} | {e['feet']:.0f} | {e['runs']} | {_where(e['sheets'], ' ft')} |")
    if given:
        L += ["", "## Drops and risers from entered heights", "", "Not included in the plan footage above.", "", "| What | System | Size | Feet |", "|---|---|---|---|"]
        L += [f"| {v['what']} | {v['system'] or NL} | {v['size'] + chr(34) if v['size'] else NL} | {'height needed' if v['feet'] is None else v['feet']} |" for v in verticals(given)]
    L += ["", "## Counts from tags on plans", "", "| Tag | Size | Count | By sheet |", "|---|---|---|---|"]
    for (n, z), e in counts(sheets):
        if e["plan"]:
            L.append(f"| {n} | {z} | {e['plan']} | {_where(e['sheets'])} |")
    L += ["", "## Questions to settle", ""] + [f"- **{a}**: {b}" for a, b in questions(sheets)]
    for s in sheets:
        for t in s["tables"]:
            if len(t["cells"]) <= 60:
                L += ["", f"## {s['number']}: {t['name'] or 'table'}", ""]
                rows = [[c.replace("|", "/") for c in r] for r in t["cells"]]
                L += ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * len(rows[0])] + ["| " + " | ".join(r) + " |" for r in rows[1:]]
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


def data(sheets, every, path):
    path.write_text(json.dumps({"sheets": sheets, "other_sheets": [s for s in every if not s["detail"]]}, indent=1), encoding="utf-8")
