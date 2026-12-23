"""Sheet number, title, views and scales, the scale check, and schedules."""
import math
import re
from dataclasses import dataclass

import cv2
import numpy as np

from . import words as W

TITLE = re.compile(r"\b(PLANS?|SCHEDULES?|DETAILS?|RISERS?|NOTES?|LEGENDS?|DIAGRAMS?|ELEVATIONS?|SECTIONS?|SPECIFICATIONS?|"
                   r"ISOMETRICS?|PIPING|PLUMBING|SANITARY|WASTE|WATER|VENT|GAS|STORM|COVER|SYMBOLS?|ABBREVIATIONS?)\b", re.I)
NOT_TO_MEASURE = re.compile(r"\b(RISERS?|ISOMETRICS?|DIAGRAMS?|SCHEMATICS?|DETAILS?|ELEVATIONS?|SECTIONS?|LEGENDS?|SCHEDULES?)\b", re.I)
FULL_SIZES = [(24, 18), (34, 22), (36, 24), (42, 30), (44, 34), (48, 36), (33.1, 23.4), (46.8, 33.1), (30, 22), (40, 28)]


@dataclass
class View:
    title: str
    scale: float            # feet per inch of paper; 0 = NTS
    x: float
    y: float
    measure: bool = True
    unread: bool = False    # its fraction was not readable at all
    proof: bool = False     # the scale note was misread or partly lost: use it only if the drawing proves it


def number(page, toc_label=""):
    n, t = _number(page, toc_label)
    # '50-P-1.1' in the page's own bookmark label beats lettering: area numbers keep sheets apart
    m = re.search(r"(?<![\w-])\d{2,3}-?[A-Z]{1,3}-?\d{1,3}(?:\.\d{1,2})?(?![\w.])", toc_label or "")
    if m and (t is None or t.src == "ocr" or re.sub(r"\W", "", n) in re.sub(r"\W", "", m[0])):
        return m[0], t
    return n, t


def _number(page, toc_label=""):
    best = None
    for t in page.texts:
        s = re.sub(r"^(SHEET|DWG|DRAWING)( NO\.?| NUMBER)?:?\s*", "", t.t.strip(), flags=re.I)
        n = W.sheet_number(s)
        if not n:
            continue
        x, y = t.c
        corner = math.hypot((page.w - x) / page.w, (page.h - y) / page.h)
        score = t.h - 45 * corner
        if (corner < 0.35 or t.h > 25) and (best is None or score > best[0]):
            best = (score, n, t)
    if best and best[0] > -6:
        return best[1], best[2]
    m = re.search(r"\b[A-Z]{1,3}-?\d{1,3}(?:\.\d{1,2})?\b", toc_label or "")
    return (m[0], None) if m else ("", None)


def title(page, num, ntext):
    """Title-block text near the sheet number that reads like a sheet title."""
    if ntext is None:
        return ""
    nx, ny = ntext.c
    # "Drawing Title:" with the title right under it
    for q in page.texts:
        if re.match(r"(DRAWING|SHEET|DWG)\.? (TITLE|NAME|CONTENTS?)\s*:?$", q.t.strip(), re.I) and abs(q.c[0] - nx) < 0.15 * page.w and abs(q.c[1] - ny) < 0.35 * page.h:
            under, y = [], q.y1
            for t in sorted(page.texts, key=lambda t: t.y0):
                if t is not q and -0.5 * q.h < t.y0 - y < 2.2 * t.h and t.x0 < q.x1 + 12 * t.h and t.x1 > q.x0 - 2 * t.h and (not under or abs(t.h - under[0].h) < 0.15 * t.h) \
                        and not t.t.strip().endswith(":") and t is not ntext and len(under) < 4:
                    under.append(t)
                    y = max(y, t.y1)
            if under:
                return re.sub(r"\s+", " ", " ".join(W.clean(t.t) for t in under))[:120]
    zone = [t for t in page.texts if t is not ntext and abs(t.ang) < 3 and t.h >= 7
            and abs(t.c[0] - nx) < 0.13 * page.w and -0.02 * page.h < ny - t.c[1] < 0.24 * page.h
            and len(t.t) > 2 and not W.sheet_number(t.t) and W.scale_of(t.t) is None
            and not re.search(r"SHEET|DRAWING (NO|TITLE|NUMBER)|\bTITLE:?$|PROJECT|ISSUE|REVIS|DATE|@|WWW\.", t.t, re.I)]
    hits = [t for t in zone if TITLE.search(t.t)]
    hits = [t for t in hits if not re.search("LEGEND", t.t, re.I)] or hits
    if not hits:
        return ""
    lead = max(hits, key=lambda t: t.h - 0.02 * abs(ny - t.c[1]))
    grp, grew = [lead], True
    while grew:
        grew = False
        for t in zone:
            if t in grp or abs(t.h - lead.h) > 0.12 * lead.h:
                continue
            if any((abs(t.c[1] - g.c[1]) < 1.9 * lead.h and t.x0 < g.x1 and t.x1 > g.x0) or
                   (abs(t.c[1] - g.c[1]) < 0.3 * lead.h and max(t.x0 - g.x1, g.x0 - t.x1) < lead.h) for g in grp):
                grp.append(t)
                grew = True
    grp.sort(key=lambda t: (round(t.c[1] / max(1, lead.h / 2)), t.x0))
    return re.sub(r"\s+", " ", " ".join(W.clean(t.t) for t in grp))[:120]


def views(page, sheet_title="", num=""):
    """Every scale label with the view title it belongs to."""
    found = [(t, W.scale_of(t.t) if not W.scale_unread(t.t) else 4.0) for t in page.texts if len(t.t) < 90]
    found = [(t, s) for t, s in found if s is not None]
    # a column of different scales is a printed set of scale bars, not view scales
    drop = set()
    for t, s in found:
        col = {round(b, 2) for a, b in found if abs(a.c[0] - t.c[0]) < 12}
        row = {round(b, 2) for a, b in found if abs(a.c[1] - t.c[1]) < 12}
        if max(len(col), len(row)) >= 4:
            drop.add(id(t))
    out, tall = [], []
    for t, s in found:
        if id(t) in drop:
            continue
        near = [u for u in page.texts if u is not t and u.h >= 0.95 * t.h and abs(u.ang - t.ang) < 3 and len(u.t) > 4
                and -0.5 * t.h < t.c[1] - u.c[1] < 60 and u.x0 < t.x1 + 220 and u.x1 > t.x0 - 60
                and W.scale_of(u.t) is None and not W.sheet_number(u.t) and re.search(r"[A-Za-z]{3}", u.t)]
        head = max(near, key=lambda u: (u.h - 0.12 * abs(t.c[1] - u.c[1]) + (4 if TITLE.search(u.t) else 0)), default=None)
        name = W.clean(head.t) if head else ""
        tall.append(head.h if head else 0)
        if not name:
            name = W.clean(re.split(r"SCALE|N\.?T\.?S|\d+(?:/\d+)?\s*\"", t.t, flags=re.I)[0])
        name = name or sheet_title
        v = View(name[:90], s, t.c[0], t.c[1], not NOT_TO_MEASURE.search(name) and s > 0)
        v.unread = W.scale_unread(t.t)
        v.proof = v.unread or W.scale_lost_fraction(t.t)
        in_block = t.x0 > 0.86 * page.w and t.c[1] > 0.7 * page.h
        if in_block and sheet_title:
            v.title = sheet_title[:90]
        if NOT_TO_MEASURE.search(sheet_title) and not re.search(r"\bPLANS?\b", f"{sheet_title} {v.title}", re.I):
            v.measure = False                 # a sheet of isometrics or details
        out.append((v, in_block))
    real = [v for v, b in out if not b]
    corner = [v for v, b in out if b and not v.unread]
    if len(real) == 1 and real[0].unread and len({v.scale for v in corner}) == 1:       # same note again by the scale bar
        real[0].scale, real[0].unread, real[0].proof = corner[0].scale, False, True
    uniq = []
    for v in real or [v for v, b in out if b]:
        if not any(abs(v.x - q.x) < 5 and abs(v.y - q.y) < 5 for q in uniq):
            uniq.append(v)
    # 3D views and details often carry a title but no scale. They still own the lines above them.
    heads = [h for h in tall if h]
    marks = [t.c for t in page.texts if num and t.t.strip() == num and t.c[0] < 0.86 * page.w]
    for t in page.texts:
        if len(t.t) < 6 or t.c[0] > 0.86 * page.w or not any(abs(t.h - h) < 0.04 * h for h in heads) or any(W.clean(t.t)[:90] == v.title for v in uniq):
            continue
        bubble = any(-6 < t.x0 - x < 6 * t.h and abs(t.c[1] - y) < 3 * t.h for x, y in marks)
        if bubble and not any(abs(v.x - t.c[0]) < 250 and 0 <= v.y - t.c[1] < 60 for v in uniq):
            uniq.append(View(W.clean(t.t)[:90], 0, t.c[0], t.c[1], False))
    return uniq


def legends(page, kind=r"\b(LEGEND|SYMBOLS|ABBREVIATIONS)\b"):
    """Boxes around legends, whose sample lines and labels are not pipe."""
    out = []
    for q in page.texts:
        if not re.search(kind, q.t, re.I) or len(q.t) > 45 or re.search(r"\b(SEE|REFER)\b", q.t, re.I) or abs(q.ang) > 3:
            continue
        x0, x1, y1 = q.x0, max(q.x1, q.x0 + 10 * q.h), q.y1
        rows = 0
        for t in sorted((t for t in page.texts if t.y0 > q.y0 + 0.5 * q.h and t is not q), key=lambda t: t.y0):
            if t.y0 - y1 > 34 or y1 - q.y0 > 0.6 * page.h:
                break
            if max(x1, t.x1) - min(x0, t.x0) > 0.3 * page.w:
                continue                      # the notes in the next column
            if t.x0 < x1 + 60 and t.x1 > x0 - 60 and t.x1 - t.x0 < 0.25 * page.w:
                x0, x1, y1, rows = min(x0, t.x0), max(x1, t.x1), max(y1, t.y1), rows + 1
        if rows >= 4 and x1 - x0 < 0.35 * page.w:
            out.append((x0 - 90, q.y0 - 6, x1 + 40, y1 + 10))
    return out


def view_for(vs, x, y):
    """Titles sit under their view, so take the nearest one below."""
    if not vs:
        return None
    if len(vs) == 1:
        return vs[0]
    return min(vs, key=lambda v: (v.y - y if v.y >= y - 5 else 4 * (y - v.y) + 400) + 0.55 * abs(v.x - x))


def paper_note(page):
    a, b = sorted((page.w / 72, page.h / 72), reverse=True)
    if any(abs(a - x) < 0.6 and abs(b - y) < 0.6 for x, y in FULL_SIZES):
        return ""
    return f"Page is {a:.1f} x {b:.1f} in, not a standard full-size sheet. It may be a reduced print, which would make every length wrong."


def _to_witness(i, p, u, n, h):
    """Length of a dimension line carried on through its arrowheads to the witness lines."""
    square = (np.abs(u @ u[i]) < 0.05) & (n > 4)
    rel = p[square, :2] - p[i, :2]
    d, v, m = u[i], u[square], n[square]
    cr = d[0] * v[:, 1] - d[1] * v[:, 0]
    s = (rel[:, 0] * v[:, 1] - rel[:, 1] * v[:, 0]) / cr
    w = (rel[:, 0] * d[1] - rel[:, 1] * d[0]) / cr
    s = s[(w > -3) & (w < m + 3)]
    lo, hi = s[(s < 1) & (s > -1.6 * h)], s[(s > n[i] - 1) & (s < n[i] + 1.6 * h)]
    return float((hi.min() if len(hi) else n[i]) - (lo.max() if len(lo) else 0))


def check_scale(page, view, vs, lines):
    """Compare written dimensions with the lines beside them, at the stated scale.

    Returns (status, detail). lines: thin straight lines of any style.
    """
    if not view or not view.scale or not lines:
        return "could not check", "no written dimension with a matching line"
    from .runs import _arrays
    p, u, n = _arrays(lines)
    good, implied = 0, []
    for t in page.texts:
        ft = W.dimension(t.t)
        if not ft or ft < 1 or view_for(vs, *t.c) is not view:
            continue
        want = ft / view.scale * 72
        a = math.radians(t.ang)
        d = np.array([math.cos(a), math.sin(a)])
        rel = np.array(t.c) - p[:, :2]
        along = (rel * u).sum(1)
        off = np.abs(rel[:, 0] * u[:, 1] - rel[:, 1] * u[:, 0])
        near = (np.abs(u @ d) > 0.99) & (off < 1.9 * t.h) & (n > 8) & (np.abs(along - n / 2) < 0.2 * n + 6)
        if not near.any():
            continue
        L = np.concatenate([n[near], [_to_witness(i, p, u, n, t.h) for i in np.flatnonzero(near)]])
        r = L / want
        k = int(np.argmin(np.abs(np.log(r))))
        if abs(r[k] - 1) < 0.025:
            good += 1
        elif 0.2 < r[k] < 5:
            implied.append(float(r[k]))
    if good >= 2 and good >= 0.4 * (good + len(implied)):
        return "checks out", f"{good} written dimensions match the drawing"
    if len(implied) >= 3:
        med = float(np.median(implied))
        same = sum(abs(r / med - 1) < 0.03 for r in implied)
        if same >= 3 and same > good and same >= 0.5 * len(implied):
            return "MISMATCH", (f"{same} written dimensions measure {med:.2f} times what they should. "
                                "The print may be resized or the scale note wrong.")
    if good == 1:
        return "weak check", "only 1 written dimension matches"
    return "could not check", "no written dimension with a matching line"


def tables(gray, dpi, page):
    """Find ruled schedules on the picture of the page. Works for scans and linework."""
    ink = (gray < 150).astype(np.uint8) * 255
    k = dpi / 72
    hor = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, int(26 * k)), np.uint8))
    ver = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((int(9 * k), 1), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(cv2.dilate(hor | ver, np.ones((3, 3), np.uint8)), connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, _a = st[i]
        if w < 110 * k or h < 30 * k or (w > 0.88 * gray.shape[1] and h > 0.8 * gray.shape[0]):
            continue
        sub = lab[y:y + h, x:x + w] == i
        H, V = (hor[y:y + h, x:x + w] > 0) & sub, (ver[y:y + h, x:x + w] > 0) & sub
        rows = _rules(H.sum(1), 0.6 * w)
        cols = _rules(V.sum(0), 0.45 * h)
        if len(rows) < 4 or len(cols) < 3:
            continue
        X0, Y0, X1, Y1 = x / k, y / k, (x + w) / k, (y + h) / k
        rs, cs = [Y0 + r / k for r in rows], [X0 + c / k for c in cols]
        cells = [["" for _ in cs[1:]] for _ in rs[1:]]
        inside = sorted((t for t in page.texts if X0 < t.c[0] < X1 and Y0 < t.c[1] < Y1), key=lambda t: (round(t.c[1] / 3), t.x0))
        for t in inside:
            r = int(np.searchsorted(rs, t.c[1])) - 1
            c = int(np.searchsorted(cs, t.c[0])) - 1
            if 0 <= r < len(cells) and 0 <= c < len(cells[0]):
                cells[r][c] = (cells[r][c] + " " + W.clean(t.t)).strip()
        cells = [r for r in cells if any(r)]
        filled = sum(bool(c) for r in cells for c in r)
        if len(cells) < 3 or filled < 0.3 * len(cells) * len(cs[1:]) or filled < 6:
            continue
        above = [t for t in page.texts if 0 < Y0 - t.c[1] < 40 and X0 - 20 < t.c[0] < X1 + 20 and len(t.t) > 4]
        name = W.clean(max(above, key=lambda t: t.h).t) if above else ""
        if not re.search(r"SCHED|KEYNOTE|LEGEND|LIST|TABLE|INDEX", name, re.I):
            head = [c for r in cells[:1] for c in r if c]
            if len(head) == 1:
                name = head[0]
        out.append({"name": name[:80], "box": (X0, Y0, X1, Y1), "cells": cells})
    return [a for a in out if not any(a is not b and _within(a["box"], b["box"]) for b in out)]


def _within(a, b):
    return a[0] >= b[0] - 2 and a[1] >= b[1] - 2 and a[2] <= b[2] + 2 and a[3] <= b[3] + 2


def _rules(profile, need):
    idx = np.flatnonzero(profile >= need)
    if not len(idx):
        return []
    return [int(g.mean()) for g in np.split(idx, np.flatnonzero(np.diff(idx) > 2) + 1)]
