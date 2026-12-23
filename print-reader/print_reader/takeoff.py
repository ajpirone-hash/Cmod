"""Read one sheet from start to finish and return plain data for the reports."""
import colorsys
import math
import re
import time

import cv2
import numpy as np
import pymupdf

from . import page as P
from . import sheet as S
from . import words as W
from .runs import Line, _arrays, distance, fold_pairs, join, straighten

NOT_PIPE = re.compile(r"TEXT|ANNO|TTLB|TITL|BORDER|HATCH|WALL|DOOR|GLAZ|FURN|GRID|CEIL|3D|SYMB|DIM|NOTE|FIXT|EQ(P|UI)M|VIEWPORT|DETL|LEGN|LEADER", re.I)
BUILDING = re.compile(r"WALL|DOOR|GLAZ|FURN|GRID|CEIL|HATCH|FIXT|BORDER", re.I)
SHADE = {"red": (1, 0, 0), "orange": (1, .5, 0), "green": (0, .7, 0), "cyan": (0, .8, .8), "blue": (0, 0, 1), "purple": (.4, 0, .8)}
OD = {n: o for n, o in zip(["1/2", "3/4", "1", "1-1/4", "1-1/2", "2", "2-1/2", "3", "4", "5", "6", "8", "10", "12"],
                           [.625, .875, 1.125, 1.375, 1.625, 2.2, 2.7, 3.3, 4.4, 5.4, 6.5, 8.6, 10.7, 12.7])}
PRESSURE = {"Cold water", "Hot water", "Hot water return", "Tempered water", "Filtered water", "Gas"}


def line_name(st):
    layer, w, c = st
    return f"{layer or 'no layer'} | {w:g} pt | #" + "".join(f"{int(round(v * 255)):02x}" for v in (c if len(c) == 3 else (0, 0, 0)))


def is_background(st):
    c = st[2] if len(st[2]) == 3 else (0, 0, 0)
    return max(c) - min(c) < 0.15 and sum(c) / 3 > 0.4


def layer_system(layer, systems):
    if not layer or NOT_PIPE.search(layer):
        return None
    if "|" in layer:                          # a background drawing: its ST is steel, not storm
        layer = layer.rsplit("|", 1)[1]
        if not re.match(r"P[-_L]", layer, re.I):
            return None
    for tok in reversed(re.split(r"[-_ |$.]+", layer.upper())):      # P-SANR-VENT is vent
        for t in (tok, tok[1:] if tok[0:1] == "P" else ""):      # PHW, PCW
            s = W.system_of(t, systems) if len(t) > 1 else None
            if s:
                return s
    for pat, name in ((r"\bHW-?R", "Hot water return"),):
        if re.search(pat, layer, re.I):
            return name
    return None


def _long(style, lines):
    return [l for l in lines if l.length >= 14]


def _bbox_gap(t, dist, u):
    """Clear space between a label's box and a line, given the centre distance."""
    ext = np.abs((t.x1 - t.x0) / 2 * u[:, 1]) + np.abs((t.y1 - t.y0) / 2 * u[:, 0])
    return dist - ext


def _parallel(t, u):
    a = math.radians(t.ang)
    return np.abs(u[:, 0] * math.cos(a) + u[:, 1] * math.sin(a)) > 0.97


def read(path, index, opts):
    """opts: dict(ocr, threads, settings, out, number, title, tiles)."""
    t_start = time.time()
    doc = pymupdf.open(path)
    pg = doc[index]
    st = opts["settings"]
    systems = {**W.SYSTEMS, **st.get("systems", {})}
    page = P.load(pg, opts["ocr"], opts["threads"])
    try:
        toc = pg.get_label() or ""
    except Exception:
        toc = ""
    num, ntext = S.number(page, toc)
    ttl = S.title(page, num, ntext)
    out = {"index": index, "number": num or f"page {index + 1}", "title": ttl, "kind": page.kind, "w": page.w, "h": page.h,
           "notes": page.notes, "questions": [], "runs": [], "items": [], "risers": [], "tables": [], "lines": [],
           "views": [], "symbols": [], "letters": sum(len(t.t) for t in page.texts)}
    if not num:
        out["questions"].append("Sheet number was not found. Please confirm what this sheet is.")
    vs = S.views(page, ttl, num)
    override = st.get("scales", {}).get(out["number"])
    if override:
        f = W.scale_of(override) or W.scale_of(f"{override}\" = 1'-0\"")
        if f is None:
            raise SystemExit(f"Could not read the scale given for {out['number']}: {override}")
        vs = vs or [S.View(ttl, f, page.w / 2, page.h)]
        for v in vs:
            v.scale, v.measure = f, not S.NOT_TO_MEASURE.search(v.title)
    if not vs and page.kind != "no drawing" and re.search(r"PLAN", ttl, re.I):
        vs = [S.View(ttl, None, page.w / 2, page.h)]
        out["questions"].append("No scale was found, so pipe on this sheet has no lengths.")
    note = S.paper_note(page)
    if note:
        out["questions"].append(note)

    dpi = 100
    gray = P.render_gray(page.base, dpi)
    out["tables"] = S.tables(gray, dpi, page)
    boxes = [t["box"] for t in out["tables"]] + S.legends(page)

    by_style = {}
    order = np.argsort(page.style, kind="stable")
    if len(order):
        ss = page.style[order]
        for g in np.split(order, np.flatnonzero(np.diff(ss)) + 1):
            by_style[int(page.style[g[0]])] = page.segs[g]
    is_bg = {k: is_background(page.styles[k]) and not layer_system(page.styles[k][0], systems) for k in by_style}
    rho = 0.8 if page.kind == "scan" else 0.45
    flat = {k: straighten(v, k, page.texts, rho) for k, v in by_style.items() if not is_bg[k]}
    strip_x, strip_y = _title_strip(page, flat)
    solid = {}
    for *xy, w, colour in page.solid:
        if colour not in solid:
            solid[colour] = len(page.styles)
            page.styles.append((f"shaded {colour}", 0, SHADE[colour]))
            flat[solid[colour]] = []
        flat[solid[colour]].append(Line(*xy, solid[colour], pair=w))
    solid = set(solid.values())
    for v in vs:
        if v.proof:                           # let the written dimensions say which standard scale it is
            seen = [l for k in flat if k not in solid for l in flat[k] if l.length > 8] + \
                   [Line(*map(float, q), k) for k in flat if k in by_style for q in by_style[k] if math.hypot(q[2] - q[0], q[3] - q[1]) > 8]
            said = v.scale
            for v.scale in (said, 4.0, 8.0, 16.0, 16 / 3, 2.0, 32.0):
                if S.check_scale(page, v, vs, seen)[0] == "checks out":
                    v.unread = False
                    break
            else:
                v.scale = said

    def on_drawing(x, y):
        return x < strip_x and y < strip_y and not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in boxes)

    # ---- tags
    tags, labels, unclear = [], [], []
    for t in page.texts:
        if not on_drawing(*t.c):
            continue
        g = W.pipe_tag(t.t, systems)
        v = S.view_for(vs, *t.c)
        s = W.clean(t.t)
        if (g and g["vertical"]) or (len(s) <= 60 and W.size_mentions(s) and re.search(r"\b(UP|DN|DOWN|DROP|RISER|RISE)\b", s, re.I)):
            out["risers"].append({"text": s, "size": g["size"] if g else ", ".join(W.size_mentions(s)), "system": g["system"] if g else None,
                                  "x": t.c[0], "y": t.c[1], "view": v.title if v else "", "src": t.src, "plan": bool(v and v.measure)})
        elif g and solid and t.src == "ocr" and not g["system"]:
            unclear.append((t, s))                # among drawn dimensions a lone size is usually a piece of one
        elif g:
            tags.append((t, g))
        elif W.system_of(t.t, systems) and not (solid and t.src == "ocr" and len(t.t.strip()) < 2):     # a flow arrow reads as V
            labels.append((t, W.system_of(t.t, systems)))
        elif len(s) <= 24 and len(W.size_mentions(s)) >= 1 and not W.item_tag(s) and W.scale_of(s) is None and W.dimension(s) is None:
            unclear.append((t, s))
        it = W.item_tag(t.t)
        if it and not W.system_of(it[0], systems):
            out["items"].append({"name": it[0], "size": it[1], "mult": it[2], "x0": t.x0, "y0": t.y0, "x1": t.x1, "y1": t.y1,
                                 "view": v.title if v else "", "plan": bool(v and v.measure), "src": t.src})

    # ---- which linework is pipe
    votes, led, beside = ({k: 0 for k in flat} for _ in range(3))
    pool = [l for k in flat for l in flat[k] if l.length >= 14 and l.length < 0.8 * max(page.w, page.h) and on_drawing((l.x0 + l.x1) / 2, (l.y0 + l.y1) / 2)]
    if pool:
        for t, g in tags:
            d, along, n, u = distance(pool, *t.c)
            gap = _bbox_gap(t, d, u)
            ok = (gap < 0.9 * t.h) & (along > 0) & (along < n) & (n > 1.4 * max(t.x1 - t.x0, t.y1 - t.y0))
            if ok.any():
                l = pool[int(np.argmin(np.where(ok, gap, 1e9)))]
                own = min(math.hypot(max(t.x0 - x, 0, x - t.x1), max(t.y0 - y, 0, y - t.y1)) for x, y in ((l.x0, l.y0), (l.x1, l.y1)))
                if own > 0.8 * t.h:               # a line that starts at the words is their leader
                    votes[l.style] += 1
                    beside[l.style] += 1
        starts = _Leaders(page, (), 7 if solid else 10)
        styles_in_pool = np.array([l.style for l in pool])
        halves = np.array([l.pair if l.style in solid else 0.0 for l in pool]) / 2
        banded = np.isin(styles_in_pool, list(solid))
        for t, g in tags:
            for tip, own, way in starts.ends(t):
                if own in led:
                    led[own] += 1
                d, along, n, u = distance(pool, *tip)
                hit = (d < 5) & (along > 1.5) & (along < n - 1.5) & (styles_in_pool != own)
                if hit.any():
                    votes[pool[int(np.argmin(np.where(hit, d, 1e9)))].style] += 1
                    break
                if solid:                         # the leader stops at an oval drawn round the pipe
                    for step in range(0, 15, 2):
                        d, along, n, u = distance(pool, *(tip + way * step))
                        hit = banded & (d - halves < 1.6) & (along > 0) & (along < n)
                        if hit.any():
                            break
                    if hit.any():
                        votes[pool[int(np.argmin(np.where(hit, d, 1e9)))].style] += 1
                        break
        for t, _ in labels:                       # '--- G ---'
            d, along, n, u = distance(pool, *t.c)
            hit = (d < 0.4 * t.h + 2.5) & (along > 0) & (along < n) & (n > 4 * t.h) & (_parallel(t, u) | (len(t.t) <= 2))
            for k in {pool[i].style for i in np.flatnonzero(hit)}:
                votes[k] += 1
    top = max(votes.values(), default=0)
    named = {k for k in flat if layer_system(page.styles[k][0], systems)
             or (re.search(r"PIPE|PIPING|\bPIP\b", page.styles[k][0], re.I) and not NOT_PIPE.search(page.styles[k][0]))}
    chosen = set(named)
    for k, v in votes.items():
        if NOT_PIPE.search(page.styles[k][0]) and page.styles[k][0]:
            continue
        c = page.styles[k][2]
        colored = len(c) == 3 and max(c) - min(c) > 0.3
        thinner = any(page.styles[j][1] > page.styles[k][1] + 0.1 and votes[j] >= 2 for j in votes)
        if led[k] >= max(3, 0.2 * len(tags)) and beside[k] < 0.35 * max(beside.values()) and thinner and not colored and k not in named:
            continue                              # this is the line the sheet uses for leaders
        if colored and v or v >= (3 if named else 2) and v >= 0.3 * top:
            chosen.add(k)
    chosen -= _wall_styles(page)
    force, skip = st.get("pipe_lines", []), st.get("ignore_lines", [])
    for k in flat:
        nm = line_name(page.styles[k])
        if nm in force:
            chosen.add(k)
        if nm in skip:
            chosen.discard(k)
    for k in flat:
        ls = _long(k, flat[k])
        if ls and (votes[k] or k in chosen or sum(l.length for l in ls) > 1500):
            out["lines"].append({"line": line_name(page.styles[k]), "pipe": k in chosen, "tags": votes[k],
                                 "long": len(ls), "inches": round(sum(l.length for l in ls) / 72, 1)})

    measurable = any(v.measure or v.scale is None for v in vs)
    if not measurable:
        chosen = set()
    elif not chosen:
        out["questions"].append("Could not tell which lines are pipe on this sheet, so nothing was measured. "
                                "Name the pipe lines in settings.json (see the Linework sheet).")

    for k in solid - chosen:
        ft = sum(l.length for l in flat[k] if l.length > 9 and on_drawing((l.x0 + l.x1) / 2, (l.y0 + l.y1) / 2) and on_drawing(l.x0, l.y0))
        f = next((v.scale for v in vs if v.scale and v.measure), None)
        if measurable and f and ft / 72 * f >= 3:
            out["questions"].append(f"Solid {page.styles[k][0].split()[-1]} pipe or shapes ({ft / 72 * f:.0f} ft) have no tag that could be read, so they are "
                                    "not in the lengths. If this is pipe, add its line name to pipe_lines in settings.json.")

    # ---- runs
    lines, doubles, unseen = [], set(), 0.0
    for k in chosen:
        ls = []
        for l in flat[k]:
            mx, my = (l.x0 + l.x1) / 2, (l.y0 + l.y1) / 2
            if l.length < 3 or (l.length > 0.8 * max(page.w, page.h) and k not in solid) or not on_drawing(mx, my):
                continue
            if any(t.x0 - .9 * t.h < min(l.x0, l.x1) and max(l.x0, l.x1) < t.x1 + .9 * t.h and
                   t.y0 - .9 * t.h < min(l.y0, l.y1) and max(l.y0, l.y1) < t.y1 + .9 * t.h for t in page.texts
                   if abs(t.c[0] - mx) < 150 and abs(t.c[1] - my) < 150):
                continue                      # letters, underlines and tag boxes
            if k not in solid and not _visible(gray, dpi, l):
                unseen += l.length            # clipped or covered in the PDF: you would not see it either
                continue
            ls.append(l)
        v = max((v for v in vs if v.scale), key=lambda v: 1 / v.scale, default=None)
        max_sep = (13 / 12 / v.scale * 72) if v else 14
        ls, dbl = (ls, False) if k in solid else fold_pairs(ls, min(max_sep, 40))
        if dbl:
            doubles.add(k)
        lines += ls
    runs = join(lines)
    nets = {}
    for r in runs:
        nets.setdefault(r.net, []).append(r)

    owner, alll = [], []
    for ri, r in enumerate(runs):
        for l in r.lines:
            alll.append(l)
            owner.append(ri)
    owner = np.array(owner, int)
    leaders = _Leaders(page, chosen, 7 if solid else 10)
    found = {}
    missed = []
    if alll:
        for t, g in tags:
            ri, how = _attach(t, g, alll, owner, runs, leaders, (2, 4, 6, 8, 10, 12, 14) if solid else (3, 6, 9), bool(solid))
            if ri is None:
                missed.append((t, how))
            else:
                found.setdefault(ri, []).append((t, g, how))
        for t, s in labels:
            d, along, n, u = distance(alll, *t.c)
            ok = (d < 0.45 * t.h + np.array([l.pair for l in alll]) / 2) & (along > -t.h) & (along < n + t.h) & (_parallel(t, u) | (len(t.t) <= 2))
            if ok.any():
                r = runs[owner[int(np.argmin(np.where(ok, d, 1e9)))]]
                by_layer = layer_system(page.styles[r.style][0], systems)
                if t.src == "ocr" and len(t.t.strip()) <= 2 and by_layer and by_layer != s:
                    continue                      # an arrowhead read as a V does not outvote the layer name
                if r.system and r.system != s:
                    r.notes.append(f"Two system labels: {r.system} and {s}")
                    r.system_src = "conflict"
                else:
                    r.system, r.system_src = s, "label on line"
    else:
        missed = [(t, "no pipe line found near it") for t, _ in tags]

    for ri, hits in found.items():
        r = runs[ri]
        sizes = {g["size"] for _, g, _ in hits}
        syss = {g["system"] for _, g, _ in hits if g["system"]}
        kind = r.system or layer_system(page.styles[r.style][0], systems) or (next(iter(syss)) if len(syss) == 1 else "")
        small = {z for z in sizes if W.inches(z) < 1.25} if re.search(r"waste|vent|storm|drain", kind, re.I) and "Condensate" not in kind else set()
        if small:
            r.size_src = "conflict"
            r.notes.append("Tag nearby says " + ", ".join(f'{z}"' for z in sorted(small)) + f", too small for {kind.lower()}; not used")
            sizes -= small
            hits = [h for h in hits if h[1]["size"] in sizes]
        if small:
            pass
        elif len(sizes) == 1:
            r.size = sizes.pop()
            r.size_src = hits[0][2] + (" (OCR)" if hits[0][0].src == "ocr" else "")
        else:
            r.size_src = "conflict"
            r.notes.append("More than one size tag: " + ", ".join(sorted(sizes, key=W.inches)))
        if len(syss) == 1:
            r.system, r.system_src = syss.pop(), "tag"
        elif len(syss) > 1:
            r.system, r.system_src = None, "conflict"
            r.notes.append("More than one system tag: " + ", ".join(sorted(syss)))
        if any(g["existing"] for _, g, _ in hits):
            r.notes.append("Tagged existing")
    linesys = st.get("line_systems", {})
    for r in runs:
        big = max(r.lines, key=lambda l: l.length)
        nm = line_name(page.styles[r.style])
        given = linesys.get(f"{nm} | {big.dash}") or linesys.get(nm)
        if given:
            r.system, r.system_src = given, "settings"
        elif not r.system and r.system_src != "conflict":
            if re.search(r"(?<![A-Z])(EXST|EXIST(ING)?|DEMO)(?![A-Z])", page.styles[r.style][0], re.I):
                r.notes.append("Existing (layer name)")
            s = layer_system(page.styles[r.style][0], systems)
            if s:
                r.system, r.system_src = s, "layer name"
    for rs in nets.values():
        have = {r.system for r in rs if r.system}
        if len(have) == 1 and have <= PRESSURE and not any(r.system_src == "conflict" for r in rs):
            for r in rs:
                if not r.system:
                    r.system, r.system_src = next(iter(have)), "joined to labeled pipe"

    # on a colored model picture one color is one system, when every tag on that color agrees
    for k in solid & chosen:
        mine = [r for r in runs if r.style == k]
        wide = lambda r: max(r.lines, key=lambda l: l.length).pair
        for r in [r for r in mine if not r.system and r.system_src != "conflict"]:
            # gravity and pumped waste share a color, so the width must match a tagged pipe too
            like = {q.system for q in mine if q.system_src == "tag" and abs(math.log(wide(r) / wide(q))) < 0.2}
            if len(like) == 1:
                r.system, r.system_src = like.pop(), "same color and width as tagged pipe"

    dropped, kept, loose = 0.0, [], set()
    sure = {k for k in chosen if k in named or k in solid and votes[k] or line_name(page.styles[k]) in force
            or (votes[k] >= 5 and len(page.styles[k][2]) == 3 and max(page.styles[k][2]) - min(page.styles[k][2]) > 0.3)}
    for rs in nets.values():
        if not any(r.size or r.system or r.notes or r.style in sure for r in rs):
            loose |= {id(r) for r in rs}          # nothing says this is pipe: boxes, fixtures, matchlines
        tagged = any(r.size or r.system_src in ("label on line", "tag") for r in rs)
        if not tagged and (sum(r.length for r in rs) < 16 or max(l.length for r in rs for l in r.lines) < 9):
            dropped += sum(r.length for r in rs)
            continue
        for r in rs:
            if r.length < 2 and not r.size:
                continue
            kept.append((r, sorted({q.size for q in rs if q.size}, key=W.inches)))
    kept.sort(key=lambda k: (id(k[0]) in loose, k[0].system or "~", -k[0].length))
    checks = {}
    # dimension lines can be any line on the sheet
    dimlines = [l for k in flat if k not in chosen for l in flat[k] if l.length > 8]
    if solid:                                 # a row of dimensions end to end was merged into one line: use the strokes too
        dimlines += [Line(*map(float, q), k) for k in flat if k in by_style and k not in chosen for q in by_style[k]
                     if math.hypot(q[2] - q[0], q[3] - q[1]) > 8]
    for v in vs:
        status, detail = ("not to scale", "") if v.scale == 0 else S.check_scale(page, v, vs, dimlines) if v.scale else ("no scale", "")
        checks[id(v)] = [status, detail]
    widths, owners = {}, []
    # what each tagged size measures on this sheet; the only safe yardstick for small pipe
    yard = {}
    for r, _ in kept:
        big = max(r.lines, key=lambda l: l.length)
        if r.size and r.style in solid:
            yard.setdefault(r.size, []).append(big.pair)
    yard = {z: float(np.median(w)) for z, w in yard.items()}
    for n, (r, near) in enumerate(kept, 1):
        x, y = r.mid
        v = S.view_for(vs, x, y)
        scale = v.scale if v and v.measure and v.scale else None
        drawn = None
        pairs = [l.pair for l in r.lines if l.pair]
        if scale and pairs:
            wide = float(np.median(pairs)) / 72 * scale * 12
            drawn = min(OD, key=lambda k: abs(math.log(OD[k] / wide)))
            if r.style in solid:
                like = [z for z, y in yard.items() if abs(math.log(np.median(pairs) / y)) < 0.09]
                if not r.size:
                    drawn = like[0] if len(like) == 1 else drawn if wide > 3.2 else None
            if r.size in OD:
                widths.setdefault(id(v), []).append(wide / OD[r.size])
                if abs(math.log(wide / OD[r.size])) > 0.35:
                    r.notes.append(f"Tag says {r.size}\" but the pipe is drawn about {drawn}\" wide")
        if not r.size and near:
            r.notes.append("Joined to pipe tagged " + ", ".join(f'{s}"' for s in near))
        if v and not v.measure and v.scale is not None:
            continue
        owners.append((id(v), len(out["runs"])))
        out["runs"].append({
            "id": f"{out['number']}-{n}", "confirmed": id(r) not in loose, "system": r.system, "system_src": r.system_src, "size": r.size, "size_src": r.size_src,
            "feet": round(r.length / 72 * scale, 1) if scale else None, "view": v.title if v else "", "line": line_name(page.styles[r.style]),
            "dash": max(r.lines, key=lambda l: l.length).dash, "drawn": drawn, "joined": near[0] if len(near) == 1 else None, "notes": "; ".join(dict.fromkeys(r.notes)),
            "segs": [[round(c, 1) for c in (l.x0, l.y0, l.x1, l.y1)] for l in r.lines]})
    for v in vs:
        w = widths.get(id(v), [])
        c = checks[id(v)]
        if len(w) >= (3 if solid else 4) and c[0] in ("could not check", "weak check"):
            med = float(np.median(w))
            if 0.82 < med < 1.18:
                c[:] = ["checks out", f"pipe drawn to width matches {len(w)} size tags"]
            elif med < 0.7 or med > 1.4:
                c[:] = ["MISMATCH", f"pipe is drawn {med:.2f} times the width its {len(w)} size tags call for"]
        mine = [out["runs"][i] for q, i in owners if q == id(v)]
        if v.proof and (v.unread or c[0] not in ("checks out", "weak check")):
            for r in mine:
                r["feet"] = r["drawn"] = None
            if mine:
                out["questions"].append(f"The scale note for \"{v.title}\" could not be read for certain{'' if v.unread else f' (probably {W.scale_name(v.scale)})'} and nothing on the "
                                        "drawing proves it, so its pipe has no lengths. Put the scale in settings.json.")
            v.scale = None
        if c[0] == "checks out":
            for r in mine:
                if "Tag says" in r["notes"]:              # the drawing contradicts itself or the tag was misread
                    r["notes"] = r["notes"].replace("Tag says", "Tag not used: it says")
                    r["size"], r["size_src"] = None, "conflict"
                r["proven"] = True
        out["views"].append({"title": v.title, "scale": W.scale_name(v.scale), "check": c[0], "detail": c[1], "measure": bool(v.measure and v.scale),
                             "feet_per_inch": v.scale or None, "at": [round(v.x, 1), round(v.y, 1)]})
        if c[0] == "MISMATCH":
            out["questions"].append(f"Scale problem in \"{v.title}\": {c[1]} Do not use these lengths until it is settled.")
        elif c[0] in ("could not check", "weak check") and v.measure and out["runs"]:
            out["questions"].append(f"Scale {W.scale_name(v.scale)} for \"{v.title}\" is not proven ({c[1]}). Check one known distance.")
    _ask(out, missed, unclear, unseen, dropped, page)
    if page.skew:                             # the marked-up copy is the original, crooked sheet
        for r in out["runs"]:
            r["segs"] = [[round(c, 1) for c in (*page.back(a, b), *page.back(c_, d))] for a, b, c_, d in r["segs"]]
        for i in out["items"]:
            w, h = i["x1"] - i["x0"], i["y1"] - i["y0"]
            x, y = page.back(i["x0"] + w / 2, i["y0"] + h / 2)
            i.update(x0=x - w / 2, x1=x + w / 2, y0=y - h / 2, y1=y + h / 2)
        for i in out["risers"]:
            i["x"], i["y"] = page.back(i["x"], i["y"])
    out["symbols"] = _symbols(pg, out["number"], st.get("symbols", {}), opts)
    if opts["tiles"]:
        out["tiles"] = _tiles(pg, out["number"], opts)
    out["seconds"] = round(time.time() - t_start, 1)
    return out


def _wall_styles(page):
    """Colored line types that the sheet's own partition legend says are walls (often printed lighter on the plan)."""
    def hue(st):
        c = st[2] if len(st[2]) == 3 else (0, 0, 0)
        return colorsys.rgb_to_hsv(*c)[0] if max(c) - min(c) > 0.3 else None
    walls = set()
    for box in S.legends(page, r"\b(PARTITION|WALL|FIRE|LIFE SAFETY)\b.*LEGEND"):
        s = page.segs
        inside = (s[:, 0] > box[0]) & (s[:, 2] > box[0]) & (s[:, 0] < box[2]) & (s[:, 2] < box[2]) & (s[:, 1] > box[1]) & (s[:, 3] > box[1]) \
            & (s[:, 1] < box[3]) & (s[:, 3] < box[3]) & (np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]) > 6)
        walls |= {(page.styles[k][1], round(hue(page.styles[k]), 2)) for k in np.unique(page.style[inside]) if hue(page.styles[k]) is not None}
    return {k for k, q in enumerate(page.styles) if hue(q) is not None and (q[1], round(hue(q), 2)) in walls}


def _title_strip(page, flat):
    """Where the title block starts, from the long border rules."""
    sx, sy = page.w * 0.985, page.h * 0.985
    for ls in flat.values():
        for l in ls:
            if abs(l.x0 - l.x1) < 1 and l.length > 0.75 * page.h and 0.78 * page.w < l.x0:
                sx = min(sx, l.x0 - 1)
            if abs(l.y0 - l.y1) < 1 and l.length > 0.75 * page.w and 0.8 * page.h < l.y0:
                sy = min(sy, l.y0 - 1)
    return sx, sy


def _visible(gray, dpi, l):
    n = max(3, int(l.length / 1.5))
    k = dpi / 72
    xs = (np.linspace(l.x0, l.x1, n) * k).round().astype(int)
    ys = (np.linspace(l.y0, l.y1, n) * k).round().astype(int)
    H, W_ = gray.shape
    dark = np.full(n, 255, np.uint8)
    for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
        dark = np.minimum(dark, gray[np.clip(ys + dy, 0, H - 1), np.clip(xs + dx, 0, W_ - 1)])
    return (dark < 215).mean() > 0.35


class _Leaders:
    """Thin lines that run from a tag to the pipe it names."""

    def __init__(self, page, chosen, least=10):
        self.least = least
        self.join = 2.5 if page.kind == "scan" else 0.8      # how far apart two legs may end and still meet
        # walls, doors and other background drawings never point a tag at a pipe
        back = [i for i, q in enumerate(page.styles) if "|" in q[0] or BUILDING.search(q[0])]
        use = ~np.isin(page.style, list(chosen) + back)
        s, k = page.segs[use], page.style[use]
        n = np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1])
        s, k = s[(n > 3) & (n < 500)], k[(n > 3) & (n < 500)]
        self.k = np.concatenate([k, k])
        self.a = np.vstack([s[:, :2], s[:, 2:]])
        self.b = np.vstack([s[:, 2:], s[:, :2]])

    def tips(self, t):
        """Follow leaders that start at this label. Yields (from, to) for each leg."""
        for legs in self._walk(t):
            for i in legs:
                yield self.a[i], self.b[i]

    def ends(self, t):
        for legs in self._walk(t):
            p, q = self.a[legs[-1]], self.b[legs[-1]]
            yield q, int(self.k[legs[0]]), (q - p) / max(1e-6, np.hypot(*(q - p)))

    def _walk(self, t):
        if not len(self.a):
            return
        a = math.radians(t.ang)
        c, s = math.cos(a), math.sin(a)
        run = abs((t.x1 - t.x0) * c) + abs((t.y1 - t.y0) * s)
        rx, ry = self.a[:, 0] - t.c[0], self.a[:, 1] - t.c[1]
        vx, vy = self.b[:, 0] - self.a[:, 0], self.b[:, 1] - self.a[:, 1]
        n = np.hypot(vx, vy)
        al, off = rx * c + ry * s, -rx * s + ry * c
        val, voff = (vx * c + vy * s) / n, (-vx * s + vy * c) / n
        for sgn in (1, -1):
            # off either end of the words, heading away
            end = al * sgn - run / 2
            side = (end > -0.35 * t.h) & (end < 0.9 * t.h) & (np.abs(off) < 0.75 * t.h) & (val * sgn > 0.2)
            # or straight up or down from the middle of the words
            stem = (np.abs(al) < 0.35 * run + 1) & (off * sgn > 0.3 * t.h) & (off * sgn < 1.3 * t.h) & (voff * sgn > 0.9)
            first = np.flatnonzero(side | stem)
            if self.least < 10:                   # drawn lettering underneath is full of short strokes: longest first
                first = first[np.argsort(-n[first], kind="stable")]
            for i in first[:6]:
                p, q = self.a[i], self.b[i]
                legs, start_at, total = [i], self.a[i], n[i]
                for _ in range(3):
                    e = np.hypot(self.a[:, 0] - q[0], self.a[:, 1] - q[1])
                    e[np.hypot(self.b[:, 0] - p[0], self.b[:, 1] - p[1]) < self.join - 0.3] = 1e9
                    j = int(np.argmin(e))
                    if e[j] > self.join or np.hypot(*(self.b[j] - self.a[j])) < 4:
                        break                     # end of the leader, or its arrowhead
                    p, q = self.a[j], self.b[j]
                    legs.append(j)
                    total += n[j]
                    if np.hypot(*(q - start_at)) < 1:
                        break
                if len(legs) > 1 and np.hypot(*(q - start_at)) < 1 or total < (0.4 * t.h if stem[i] else max(1.2 * t.h, 10) if self.least >= 10 else self.least):
                    continue                      # a closed shape is an arrowhead or symbol, not a leader
                gx = max(t.x0 - q[0], 0, q[0] - t.x1)
                gy = max(t.y0 - q[1], 0, q[1] - t.y1)
                if math.hypot(gx, gy) > (0.8 if self.least >= 10 else 0.45) * t.h or stem[i]:    # one that stays at the words points at nothing
                    yield legs


def _attach(t, g, lines, owner, runs, leaders, reach=(3, 6, 9), banded=False):
    d, along, n, u = distance(lines, *t.c)
    half = np.array([l.pair for l in lines]) / 2
    within = (along > -0.3 * t.h) & (along < n + 0.3 * t.h)
    inline = within & _parallel(t, u) & (d < 0.4 * t.h + half)
    if inline.any():
        return int(owner[int(np.argmin(np.where(inline, d, 1e9)))]), "tag on line"

    def pick(score, limit, how):
        i = int(np.argmin(score))
        if score[i] > limit:
            return None
        rival = score.copy()
        rival[owner == owner[i]] = 1e9
        j = int(np.argmin(rival))
        if rival[j] - score[i] < 0.12 * t.h and rival[j] < limit:
            return None, "sits between two pipes"
        return int(owner[i]), how

    best = None
    for p, q in leaders.tips(t):
        dq, al, nn, _ = distance(lines, *q)
        dq = np.where((al > -2) & (al < nn + 2), np.maximum(dq - half, 0), 1e9)
        if dq.min() <= 3.2:
            best = pick(dq, 3.2, "leader")
        elif best is None:                   # arrowheads stop the line a little short of the pipe
            v = (q - p) / max(1e-6, np.hypot(*(q - p)))
            for step in reach:
                e, al, nn, _ = distance(lines, *(q + v * step))
                e = np.where((al > -1) & (al < nn + 1), np.maximum(e - half, 0), 1e9)
                if e.min() <= 1.6:
                    best = pick(e, 1.6, "leader")
                    break
    gap = np.where(within, np.maximum(_bbox_gap(t, d, u) - half, 0), 1e9)
    if banded:                                # words that merely end near a pipe crossing their row say nothing about it
        gap = np.where(_parallel(t, u), gap, 1e9)
    beside = pick(gap, 0.9 * t.h, "tag beside line")
    if best and best[0] is not None:
        # a tag hugging one pipe while a leader touches another: not clear enough to use
        if beside and beside[0] not in (None, best[0]) and gap.min() < 0.3 * t.h and _parallel(t, u)[int(np.argmin(gap))]:
            return None, "leader and nearest pipe disagree"
        return best
    return beside or best or (None, "no pipe line found near it")


def _ask(out, missed, unclear, unseen, dropped, page):
    q = out["questions"]
    runs = [r for r in out["runs"] if r["confirmed"]]
    odd = [r for r in out["runs"] if not r["confirmed"]]
    if runs and any(re.search(r"ENLARGE", f"{v['title']} {out['title']}", re.I) for v in out["views"]):
        q.append("This sheet has enlarged plans. The same pipe and fixtures are usually on the main floor plan too. Count them once.")
    if out["kind"] == "scan" and out["runs"]:
        q.append("This sheet is a scan. Lengths and sizes traced from a busy scan miss a lot and can be wrong. Use them to find things, "
                 "not to price them, and ask for the PDF made straight from the design software.")
    if odd:
        q.append(f"{len(odd)} pieces ({sum(r['feet'] or 0 for r in odd):.0f} ft) are drawn like pipe but touch no tagged pipe. They are left out of the "
                 "totals and shown thin gray in the marked-up PDF. Look for real pipe among them.")
    none = [r for r in runs if not r["size"]]
    if none:
        ft = sum(r["feet"] or 0 for r in none)
        q.append(f"{len(none)} of {len(runs)} pipe runs have no clear size tag ({ft:.0f} ft). They are marked \"not labeled\".")
    if any(not r["system"] for r in runs):
        k = [r for r in runs if not r["system"]]
        q.append(f"{len(k)} pipe runs have no system label ({sum(r['feet'] or 0 for r in k):.0f} ft). If line type or color shows the system, "
                 "set it under line_systems in settings.json.")
    for r in runs:
        if "conflict" in (r["size_src"], r["system_src"]) or "Tag " in r["notes"]:
            q.append(f"{r['id']}: {r['notes']}")
    if missed and runs:
        q.append(f"{len(missed)} size tags could not be tied to one pipe: " + ", ".join(sorted({W.clean(t.t) for t, _ in missed})[:15]))
    if unclear and runs:
        q.append("Labels that name more than one thing, or could not be read: " + "; ".join(sorted({s for _, s in unclear})[:15]))
    for t in page.texts:
        ft = W.written_length(t.t)
        if ft and len(t.t) < 40:
            above = [u for u in page.texts if u is not t and 0 < t.c[1] - u.c[1] < 4.5 * t.h and abs(u.x0 - t.x0) < 6 * t.h and W.size_mentions(u.t)]
            q.append(f"The drawing itself gives a length: {W.clean(max(above, key=lambda u: u.c[1]).t).strip('- ') if above else ''} {ft:,.0f} LF. Check the measured feet against it.")
    if re.search(r"\bOVERALL\b", out["title"], re.I) and runs:
        q.append("This is an overall plan. The larger-scale plans show some of the same pipe again. Count it once.")
    plan = [r for r in out["risers"] if r["plan"]]
    if plan:
        q.append(f"{len(plan)} up/down callouts found. Vertical pipe is not in the lengths; heights are needed (see Risers).")
    if any(re.search(r"\bTYP\b", t.t, re.I) and len(t.t) < 40 for t in page.texts) and out["items"]:
        q.append("This sheet uses \"TYP\". Counts only include what is tagged, so check for untagged repeats.")
    if runs and (unseen > 72 or dropped > 72):
        out["notes"].append(f"Left out {unseen / 72:.1f} in of hidden lines and {dropped / 72:.1f} in of short loose pieces (paper inches).")


def tile_grid(w_pt, h_pt, dpi=200, size=1500, overlap=0.15):
    W_, H = w_pt * dpi / 72, h_pt * dpi / 72
    step = size * (1 - overlap)
    nx, ny = max(1, math.ceil((W_ - size) / step) + 1), max(1, math.ceil((H - size) / step) + 1)
    for r in range(ny):
        for c in range(nx):
            x = min(c * step, max(0, W_ - size)) if nx > 1 else 0
            y = min(r * step, max(0, H - size)) if ny > 1 else 0
            yield r + 1, c + 1, x * 72 / dpi, y * 72 / dpi, min(W_, x + size) * 72 / dpi, min(H, y + size) * 72 / dpi


def safe(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_") or "sheet"


def _tiles(pg, num, opts, dpi=200):
    d = opts["out"] / "tiles"
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for r, c, x0, y0, x1, y1 in tile_grid(pg.rect.width, pg.rect.height, dpi):
        pix = pg.get_pixmap(dpi=dpi, clip=pymupdf.Rect(x0, y0, x1, y1), alpha=False)
        a = np.frombuffer(pix.samples, np.uint8)
        if (a < 200).mean() < 0.0005:
            continue                          # blank paper
        name = f"{opts['prefix']}{safe(num)}_r{r}c{c}.png"
        pix.save(d / name)
        out.append({"file": name, "box": [round(v, 1) for v in (x0, y0, x1, y1)]})
    return out


def _symbols(pg, num, wanted, opts, dpi=200):
    """Count copies of a symbol you point at on a tile: turned and mirrored too."""
    out = []
    if not wanted:
        return out
    gray = None
    for name, w in wanted.items():
        pic = cv2.imread(str(w["image"]), cv2.IMREAD_GRAYSCALE)
        if pic is None:
            raise SystemExit(f"Symbol \"{name}\": cannot open {w['image']}")
        x0, y0, x1, y1 = w["box"]
        tpl = pic[y0:y1, x0:x1]
        if min(tpl.shape) < 8:
            raise SystemExit(f"Symbol \"{name}\": the box is too small or outside the tile")
        if gray is None:
            gray = np.ascontiguousarray(P.render_gray(pg, dpi))
        hits, seen = [], set()
        for flip in (0, 1):
            for turn in range(4):
                t = np.ascontiguousarray(np.rot90(np.fliplr(tpl) if flip else tpl, turn))
                if t.tobytes() + bytes(str(t.shape), "ascii") in seen or t.shape[0] >= gray.shape[0] or t.shape[1] >= gray.shape[1]:
                    continue
                seen.add(t.tobytes() + bytes(str(t.shape), "ascii"))
                m = cv2.matchTemplate(gray, t, cv2.TM_CCOEFF_NORMED)
                ys, xs = np.where(m >= w.get("match", 0.8))
                hits += [(float(m[y, x]), x, y, t.shape[1], t.shape[0]) for y, x in zip(ys, xs)]
        kept = []
        for h in sorted(hits, reverse=True):
            cx, cy = h[1] + h[3] / 2, h[2] + h[4] / 2
            if all(math.hypot(cx - k[1] - k[3] / 2, cy - k[2] - k[4] / 2) > 0.6 * min(tpl.shape) for k in kept):
                kept.append(h)
        k = 72 / dpi
        out += [{"name": name, "x0": x * k, "y0": y * k, "x1": (x + a) * k, "y1": (y + b) * k, "match": round(s, 2)} for s, x, y, a, b in kept]
    return out
