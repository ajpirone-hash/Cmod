"""Load one PDF page: its text and its lines, in the coordinates you see on screen.

Works out whether the page has real linework or is a scan. Pages without usable
text are read with OCR. Units are PDF points (72 per inch of paper).
"""
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf

from . import words

os.environ.setdefault("OMP_THREAD_LIMIT", "1")   # many small OCR jobs run faster on one thread each


@dataclass
class Text:
    t: str
    x0: float
    y0: float
    x1: float
    y1: float
    ang: float = 0.0      # reading direction, degrees, y down
    h: float = 8.0        # letter height
    src: str = "pdf"      # pdf or ocr

    @property
    def c(self):
        return (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2


@dataclass
class Page:
    index: int
    w: float
    h: float
    kind: str
    texts: list
    segs: np.ndarray                      # n x 4
    style: np.ndarray                     # n, index into styles
    styles: list                          # (layer, width, colour)
    notes: list = field(default_factory=list)
    label: str = ""
    skew: float = 0.0                     # degrees; everything here is on the levelled sheet
    solid: list = field(default_factory=list)      # pipe drawn as coloured bands, see shaded_pipe
    base: object = None                   # the levelled page, when the scan was crooked

    def back(self, x, y):
        """Levelled sheet -> the sheet as scanned."""
        if not self.skew:
            return x, y
        a = np.radians(self.skew)
        dx, dy = x - self.w / 2, y - self.h / 2
        return float(self.w / 2 + dx * np.cos(a) - dy * np.sin(a)), float(self.h / 2 + dx * np.sin(a) + dy * np.cos(a))


def _pt(m, p):
    return p[0] * m.a + p[1] * m.c + m.e, p[0] * m.b + p[1] * m.d + m.f


def pdf_texts(page):
    m, out, seen = page.rotation_matrix, [], set()
    for b in page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE)["blocks"]:
        for ln in b.get("lines", []):
            s = "".join(sp["text"] for sp in ln["spans"]).strip()
            if not s or not ln["spans"]:
                continue
            r = pymupdf.Rect(ln["bbox"]) * m
            r.normalize()
            dx, dy = ln["dir"]
            ang = math.degrees(math.atan2(dx * m.b + dy * m.d, dx * m.a + dy * m.c))
            key = (s, round(r.x0), round(r.y0))
            if key in seen:       # the same words printed twice on top of each other
                continue
            seen.add(key)
            out.append(Text(s, r.x0, r.y0, r.x1, r.y1, round(ang, 1), ln["spans"][0]["size"]))
    # AutoCAD keeps SHX lettering as hidden comments
    for a in page.annots() or []:
        if "SHX" in (a.info.get("title") or "") and a.info.get("content"):
            r = pymupdf.Rect(a.rect) * m
            r.normalize()
            vertical = r.height > 1.5 * r.width and len(a.info["content"]) > 1
            out.append(Text(a.info["content"].strip(), r.x0, r.y0, r.x1, r.y1, -90.0 if vertical else 0.0,
                            min(r.width, r.height)))
    return join_fractions(out)


def join_fractions(texts):
    """Stacked fractions come out as separate '3' and '4"'. Put them back together."""
    def frame(t, u):      # position of u in t's reading direction: (along, below)
        a = math.radians(t.ang)
        dx, dy = u.c[0] - t.c[0], u.c[1] - t.c[1]
        return dx * math.cos(a) + dy * math.sin(a), -dx * math.sin(a) + dy * math.cos(a)

    def run(t):
        return abs((t.x1 - t.x0) * math.cos(math.radians(t.ang))) + abs((t.y1 - t.y0) * math.sin(math.radians(t.ang)))

    bottoms = [t for t in texts if re.match(r"^(2|4|8|16)(\"|”|$)", t.t)]
    gone = set()
    for b in bottoms:
        for a in texts:
            if a is b or id(a) in gone or abs(a.ang - b.ang) > 2 or not re.search(r"(^|\s)[1357]$", a.t):
                continue
            if abs(a.c[0] - b.c[0]) > 80 or abs(a.c[1] - b.c[1]) > 80:
                continue
            along, below = frame(a, b)
            start = along - run(b) / 2 - run(a) / 2      # b's start against a's end
            if -1.0 * b.h <= start <= 0.25 * b.h and 0.2 * b.h <= below <= 1.4 * b.h:
                a.t, gone_box = a.t + "/" + b.t, b
                a.x0, a.y0 = min(a.x0, b.x0), min(a.y0, b.y0)
                a.x1, a.y1 = max(a.x1, b.x1), max(a.y1, b.y1)
                a.h = max(a.h, b.h)
                gone.add(id(gone_box))
                break
    texts = [t for t in texts if id(t) not in gone]
    gone = set()
    for f in [t for t in texts if re.match(r"^[1357]/(2|4|8|16)", t.t)]:
        for a in texts:
            if a is f or not re.search(r"(^|\s)\d{1,2}$", a.t) or abs(a.ang - f.ang) > 2:
                continue
            if abs(a.c[0] - f.c[0]) > 80 or abs(a.c[1] - f.c[1]) > 80:
                continue
            along, below = frame(a, f)
            start = along - run(f) / 2 - run(a) / 2
            if -0.3 * f.h <= start <= 0.6 * f.h and abs(below) < 0.5 * f.h:
                a.t = a.t + "-" + f.t
                a.x0, a.y0 = min(a.x0, f.x0), min(a.y0, f.y0)
                a.x1, a.y1 = max(a.x1, f.x1), max(a.y1, f.y1)
                gone.add(id(f))
                break
    return [t for t in texts if id(t) not in gone]


def pdf_lines(page):
    """Every straight stroke on the page with its layer, width and colour."""
    m = page.rotation_matrix
    styles, segs, sid = {}, [], []
    for g in page.get_cdrawings():
        if g["type"] == "f" or g.get("stroke_opacity", 1) == 0:
            continue
        col = tuple(round(c, 2) for c in (g.get("color") or (0, 0, 0)))
        key = (g.get("layer") or "", round(g.get("width") or 0, 2), col)
        k = styles.setdefault(key, len(styles))
        for it in g["items"]:
            if it[0] == "l":
                a, b = _pt(m, it[1]), _pt(m, it[2])
                segs.append((*a, *b))
                sid.append(k)
    return np.array(segs, float).reshape(-1, 4), np.array(sid, int), list(styles)


def render_gray(page, dpi):
    """Picture of the page where any color of ink is dark. Plain gray turns green and yellow pipe almost white."""
    p = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    rgb = np.frombuffer(p.samples, np.uint8).reshape(p.height, p.stride)[:, :p.width * 3].reshape(p.height, p.width, 3)
    return cv2.min(cv2.min(rgb[..., 0].copy(), rgb[..., 1].copy()), rgb[..., 2].copy())


# ---------------------------------------------------------------- scans

def _hv_strokes(ink, min_len):
    """Long horizontal strokes in a black/white image -> x0,y,x1,y,thickness."""
    opened = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, min_len), np.uint8))
    n, _, st, cen = cv2.connectedComponentsWithStats(opened, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = st[i]
        thick = area / max(w, 1)
        if h <= 12 and thick >= 0.6 and w >= 3 * thick:
            out.append((x, cen[i][1], x + w, cen[i][1], thick))
    return out


def _binary(page, dpi):
    g = render_gray(page, dpi)
    return g, cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]


def find_skew(page):
    """How crooked a scan is, from its longest lines."""
    _, ink = _binary(page, 100)
    ls = cv2.HoughLinesP(ink, 1, np.pi / 3600, 250, minLineLength=ink.shape[1] // 12, maxLineGap=4)
    if ls is None:
        return 0.0
    ls = ls.reshape(-1, 4).astype(float)
    a = np.degrees(np.arctan2(ls[:, 3] - ls[:, 1], ls[:, 2] - ls[:, 0]))
    a = (a + 45) % 90 - 45
    n = np.hypot(ls[:, 2] - ls[:, 0], ls[:, 3] - ls[:, 1])[np.abs(a) < 3]
    a = a[np.abs(a) < 3]
    if len(a) < 4:
        return 0.0
    o = np.argsort(a)
    w = np.cumsum(n[o])
    return float(a[o][np.searchsorted(w, w[-1] / 2)])


def level(page, skew, dpi=300):
    """A straightened picture of the page, same size, as a page of its own."""
    g = render_gray(page, dpi)
    H, W = g.shape
    g = cv2.warpAffine(g, cv2.getRotationMatrix2D((W / 2, H / 2), skew, 1.0), (W, H), flags=cv2.INTER_LINEAR, borderValue=255)
    doc = pymupdf.open()
    new = doc.new_page(width=page.rect.width, height=page.rect.height)
    new.insert_image(new.rect, stream=cv2.imencode(".png", g, [cv2.IMWRITE_PNG_COMPRESSION, 1])[1].tobytes())
    return doc, new


def pens(thick, length):
    """Split measured line widths into the pens that drew them: cut only where few lines fall."""
    if not len(thick):
        return []
    step = 0.08
    h = np.bincount((np.minimum(thick, 6) / step).astype(int), weights=length, minlength=int(6 / step) + 8)
    h = np.convolve(h, [1, 2, 1], "same") / 4
    cuts, peak, low, at = [], h[0], h[0], 0
    for i in range(1, len(h)):
        if h[i] < low:
            low, at = h[i], i
        if h[i] > 0.01 * h.max() and low < 0.3 * min(peak, h[i:i + 5].max()):
            cuts.append(at * step + step / 2)
            peak = low = h[i]
        elif h[i] > peak:
            peak = low = h[i]
    return cuts


def _slanted(ink, least):
    """Single straight strokes at any angle, arrowhead or not. ink: what is left once the other lines are taken out."""
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    out = []
    for i in np.flatnonzero(np.hypot(st[:, 2], st[:, 3]) >= least):
        x, y, w, h, area = st[i]
        if i == 0 or area > 12 * np.hypot(w, h):
            continue
        ys, xs = np.nonzero(lab[y:y + h, x:x + w] == i)
        pt = np.column_stack([xs, ys]).astype(np.float32)
        vx, vy, cx, cy = cv2.fitLine(pt, cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
        if (np.abs((pt[:, 0] - cx) * vy - (pt[:, 1] - cy) * vx) < 2.2).mean() < 0.7:
            continue
        a = (pt[:, 0] - cx) * vx + (pt[:, 1] - cy) * vy
        out.append((x + cx + vx * a.min(), y + cy + vy * a.min(), x + cx + vx * a.max(), y + cy + vy * a.max()))
    return np.array(out, float).reshape(-1, 4)


def scan_lines(page, dpi=200):
    """Trace lines on a levelled scan: level, plumb and 45 degree, then leaders at any angle."""
    g, ink = _binary(page, dpi)
    H, W = ink.shape
    min_len = int(dpi * 0.09)
    found = []
    rest = ink.copy()
    for ang in (0, 90, 45, -45):
        c = (W / 2, H / 2)
        M = cv2.getRotationMatrix2D(c, ang, 1.0)
        cos, sin = abs(M[0, 0]), abs(M[0, 1])
        w2, h2 = int(H * sin + W * cos), int(H * cos + W * sin)
        M[0, 2] += w2 / 2 - c[0]
        M[1, 2] += h2 / 2 - c[1]
        rot = cv2.warpAffine(ink, M, (w2, h2), flags=cv2.INTER_LINEAR)
        rot = ((rot > 110) * 255).astype(np.uint8)
        inv = cv2.invertAffineTransform(M)
        for x0, y0, x1, y1, t in _hv_strokes(rot, min_len):
            p = inv @ np.array([[x0, x1], [y0, y1], [1, 1]])
            xs = np.linspace(p[0, 0], p[0, 1], 25).round().astype(int).clip(0, W - 1)
            ys = np.linspace(p[1, 0], p[1, 1], 25).round().astype(int).clip(0, H - 1)
            around = np.min([g[(ys + a).clip(0, H - 1), (xs + b).clip(0, W - 1)] for a, b in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))], axis=0)
            # true pen width, finer than a pixel: add up the ink across the line
            nx, ny = -np.sin(np.arctan2(p[1, 1] - p[1, 0], p[0, 1] - p[0, 0])), np.cos(np.arctan2(p[1, 1] - p[1, 0], p[0, 1] - p[0, 0]))
            off = np.arange(-int(t / 2 + 3), int(t / 2 + 3) + 1)[:, None]
            across = cv2.remap(g, (np.linspace(p[0, 0], p[0, 1], 25) + off * nx).astype(np.float32), (np.linspace(p[1, 0], p[1, 1], 25) + off * ny).astype(np.float32),
                               cv2.INTER_LINEAR, borderValue=255)
            wide = float(np.median((255.0 - across).sum(0) / 255))
            found.append((p[0, 0], p[1, 0], p[0, 1], p[1, 1], wide, np.median(around)))
            cv2.line(rest, tuple(int(round(v)) for v in p[:, 0]), tuple(int(round(v)) for v in p[:, 1]), 0, int(t) + 3)
    k = 72 / dpi
    f = np.array(found, float).reshape(-1, 6)
    # the lightest strokes are background only when the sheet clearly has darker ones too
    ink_level = np.percentile(f[:, 5], 10) if len(f) else 0
    gray = f[:, 5] > ink_level + 70
    n = np.hypot(f[:, 2] - f[:, 0], f[:, 3] - f[:, 1])
    names, sid = [], np.zeros(len(f), int)
    for bg in (False, True):
        m = gray == bg
        cuts = pens(f[m, 4] * k, n[m])
        which = np.digitize(f[m, 4] * k, cuts)
        for j in range(len(cuts) + 1):
            sid[np.flatnonzero(m)[which == j]] = len(names)
            t = float(np.median(f[m, 4][which == j])) * k if (which == j).any() else 0
            names.append(("picture", round(t, 1), (.5, .5, .5) if bg else (0, 0, 0)))
    ls = _slanted(rest, 9 / k)
    if len(ls):
        f = np.vstack([f[:, :4], ls])
        sid = np.concatenate([sid, np.full(len(ls), len(names))])
        names.append(("picture leader", 0.0, (0, 0, 0)))
    return f[:, :4] * k, sid, names


TEXT_LAYER = re.compile(r"TEXT|ANNO|NOTE|TIT|TTLB|LEGN|SYM|DIMS?\b|DIMENS", re.I)


PEN = 4          # stroke width used when redrawing letters for OCR, pixels
GAP = 8.5        # letters closer than this, in points, belong to one label
PASSES = [(36, ""), (48, "")]      # letter heights for the second and third reading


def _lettering(page, scan, dpi):
    """Black and white picture (255 = ink) of what could be lettering, without the long lines."""
    if scan:
        g = render_gray(page, dpi)
        _, ink = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        def without_lines(pic, inches):
            n = int(dpi * inches)
            long = cv2.morphologyEx(pic, cv2.MORPH_OPEN, np.ones((1, n), np.uint8)) | cv2.morphologyEx(pic, cv2.MORPH_OPEN, np.ones((n, 1), np.uint8))
            return cv2.subtract(pic, cv2.dilate(long, np.ones((3, 3), np.uint8)))
        out = without_lines(ink, 0.24)
        # the sheet number is big enough that its own strokes look like short lines
        y, x = int(ink.shape[0] * .8), int(ink.shape[1] * .82)
        out[y:, x:] = without_lines(ink[y:, x:], 0.7)
        return out
    segs, sid, styles = pdf_lines(page)
    k = dpi / 72
    img = np.zeros((int(page.rect.height * k) + 1, int(page.rect.width * k) + 1), np.uint8)
    lettered = [i for i, s in enumerate(styles) if TEXT_LAYER.search(s[0])]
    n = np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1])
    if np.isin(sid, lettered).sum() > 300:
        ok = np.isin(sid, lettered) & (n < 26)
    else:
        dark = [i for i, s in enumerate(styles) if len(s[2]) != 3 or sum(s[2]) / 3 < 0.4]
        ok = np.isin(sid, dark) & (n < 14)
    # underlines and box edges are longer than any letter stroke
    flat = (np.abs(segs[:, 0] - segs[:, 2]) < 0.3) | (np.abs(segs[:, 1] - segs[:, 3]) < 0.3)
    heavy = np.array([s[1] > 1.6 for s in styles] or [False])[sid]       # view titles are lettered big with a fat pen
    ok &= ~(flat & (n > np.where(heavy, 20, 14)))
    for i in np.unique(sid[ok]):
        px = np.round(segs[ok & (sid == i)] * k).astype(np.int32).reshape(-1, 2, 2)
        cv2.polylines(img, list(px), False, 255, PEN)
    return img


def _without_leader(crop):
    """Columns of a row of letters, less the bit of leader line that touches either end."""
    h, w = crop.shape
    n, _, st, _ = cv2.connectedComponentsWithStats(crop, connectivity=8)
    a, b = 0, w
    tall = np.median(st[1:, 3][st[1:, 3] > 0.25 * h]) if (st[1:, 3] > 0.25 * h).any() else h
    for x, y, cw, ch, _area in st[1:]:
        if n > 5 and ch > 1.6 * tall and cw > 1.6 * tall:            # keynote diamond or bubble after the words
            if x > 0.6 * w:
                b = min(b, x - 1)
            elif x + cw < 0.4 * w:
                a = max(a, x + cw + 1)
            continue
        if n > 2 and ch <= max(6, 0.2 * h) and cw >= 0.5 * h and 0.25 * h < y + ch / 2 < 0.75 * h:
            if x <= 2:
                a = max(a, x + cw + 1)
            elif x + cw >= w - 2:
                b = min(b, x - 1)
    return a, b


def ocr_texts(page, scan, dpi=300, threads=2, title_only=False):
    """Read lettering that is only drawn, level and sideways.

    Finds the rows of letters first, then hands OCR clean stacked rows. Feeding
    it a whole sheet makes it stall on hatching and miss small pipe tags.
    """
    import pytesseract
    ink = _lettering(page, scan, dpi)
    H, W = ink.shape
    if title_only:
        ink[:int(H * .82), :int(W * .8)] = 0
    k = 72 / dpi
    # letters are small separate marks; drop everything else
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    big = np.maximum(st[:, 2], st[:, 3])
    ok = (big >= 1.2 / k) & (big <= 60 / k)
    ok &= ~((big > 22 / k) & (st[:, 4] < 0.13 * st[:, 2] * st[:, 3]))      # leaders, boxes, arcs
    ok &= ~((st[:, 2] > 22 / k) & (st[:, 3] > 11 / k) & (st[:, 4] < 0.22 * st[:, 2] * st[:, 3]))      # keynote diamonds
    ok[0] = False
    ink = (ok[lab] * 255).astype(np.uint8)
    rows = []                                    # (rot, x, y, w, h, crop)
    for rot in (0, 90):
        img = ink if rot == 0 else cv2.rotate(ink, cv2.ROTATE_90_CLOCKWISE)
        blob = cv2.morphologyEx(img, cv2.MORPH_CLOSE, np.ones((3, int(GAP / k)), np.uint8))
        n, _, st, _ = cv2.connectedComponentsWithStats(blob, connectivity=8)
        for x, y, w, h, area in st[1:]:
            if 4.2 / k <= h <= 60 / k and w >= 0.35 * h and area > 30:
                if w > 1.2 * h or w > 5 / k:
                    crop = img[y:y + h, x:x + w]
                    a, b = _without_leader(crop)
                    ys = np.flatnonzero(crop[:, a:b].any(1)) if b - a > 0.35 * h else ()
                    if len(ys) and (a, b) != (0, w):
                        y, h, crop = y + ys[0], ys[-1] - ys[0] + 1, crop[ys[0]:ys[-1] + 1]
                    if len(ys) and h >= 4.2 / k:
                        rows.append((rot, x + a, y, b - a, h, crop[:, a:b]))
    # View titles are spaced wider than notes: put their letters back in one row
    tall = sorted((r for r in rows if r[0] == 0 and r[4] >= 12.5 / k), key=lambda r: (r[2] // 4, r[1]))
    for a in tall:
        for b in tall:
            if a is not b and b[1] > a[1] and abs(a[2] - b[2]) <= 3 and abs(a[4] - b[4]) <= 5 and 0 <= b[1] - a[1] - a[3] < 1.5 * a[4] \
                    and any(r is a for r in rows) and any(r is b for r in rows):
                y, y1 = min(a[2], b[2]), max(a[2] + a[4], b[2] + b[4])
                rows = [r for r in rows if r is not a and r is not b]
                a = (0, a[1], y, b[1] + b[3] - a[1], y1 - y, ink[y:y1, a[1]:b[1] + b[3]])
                rows.append(a)
    # Sheet numbers are lettered so large that their letters stand farther apart than words do elsewhere.
    y0, x0 = int(H * .8), int(W * .8)
    corner = ink[y0:, x0:]
    blob = cv2.morphologyEx(corner, cv2.MORPH_CLOSE, np.ones((3, int(2.4 * GAP / k)), np.uint8))
    for x, y, w, h, area in cv2.connectedComponentsWithStats(blob, connectivity=8)[2][1:]:
        if 14 / k <= h <= 60 / k and 1.2 * h < w < 9 * h:
            x, y = x + x0, y + y0
            rows = [r for r in rows if not (r[0] == 0 and x <= r[1] + r[3] / 2 <= x + w and y <= r[2] + r[4] / 2 <= y + h)]
            rows.append((0, x, y, w, h, ink[y:y + h, x:x + w]))
    if len(rows) > 6000:
        raise RuntimeError("too many marks look like letters")
    rows.sort(key=lambda r: r[3] / r[4])
    sheets = [rows[i:i + 36] for i in range(0, len(rows), 36)]

    def read(batch, tall, lead, only=""):
        """Stack rows into one clean picture and read it. lead: a known word put before each row."""
        pad, pitch = 30, tall + 44
        head = 0
        if lead:
            (tw, th), _ = cv2.getTextSize(lead, cv2.FONT_HERSHEY_SIMPLEX, 1.0, 3)
            f = tall / th
            (head, _), _ = cv2.getTextSize(lead, cv2.FONT_HERSHEY_SIMPLEX, f, 4)
            head += int(tall * 0.55)
        scaled = [cv2.resize(r[5], (max(8, int(r[3] * tall / r[4])), tall), interpolation=cv2.INTER_AREA) for r in batch]
        pic = np.full((pitch * len(batch) + pad, max(s.shape[1] for s in scaled) + 2 * pad + head), 255, np.uint8)
        for i, s in enumerate(scaled):
            y = pad + i * pitch
            if lead:
                cv2.putText(pic, lead, (pad, y + tall), cv2.FONT_HERSHEY_SIMPLEX, f, 0, 4, cv2.LINE_AA)
            pic[y:y + tall, pad + head:pad + head + s.shape[1]] = 255 - s
        cfg = "--psm 6 -c tessedit_do_invert=0" + (f" -c tessedit_char_whitelist={only}" if only else "")
        d = pytesseract.image_to_data(pic, config=cfg, output_type=pytesseract.Output.DICT, timeout=60)
        got = {}
        for i, w in enumerate(d["text"]):
            if not w.strip() or d["left"][i] + d["width"][i] / 2 < pad + head - tall * 0.3:
                continue
            r = int((d["top"][i] + d["height"][i] / 2 - pad + (pitch - tall) / 2) // pitch)
            if 0 <= r < len(batch):
                got.setdefault(r, []).append((d["left"][i], w, float(d["conf"][i])))
        out = {}
        for r, ws in got.items():
            s = " ".join(q[1] for q in sorted(ws))
            s = re.sub(r"(?<=\d)\s?[°*”“″]+|(?<=\d)''", '"', s)      # small inch marks come out as degree signs
            out[r] = (s, sum(q[2] * len(q[1]) for q in ws) / sum(len(q[1]) for q in ws))
        return out

    def settle(batch):
        first = read(batch, 40, "")
        # short labels have no context for OCR: read them again two other ways and make the readings agree
        short = [i for i, r in enumerate(batch) if r[3] < 5 * r[4]]
        again = []
        if short:
            sub = [batch[i] for i in short]
            again = [read(sub, t, "SIZE", o) for t, o in PASSES]
        out = []
        for i, row in enumerate(batch):
            s, conf = first.get(i, ("", 0))
            if i in short:
                k2 = short.index(i)
                votes = [s] + [a.get(k2, ("", 0))[0] for a in again]
                norm = [re.sub(r"[\s.,:;_=]", "", v.upper()) for v in votes]
                best = max(set(norm), key=lambda v: (norm.count(v) if v else 0, bool(words.pipe_tag(v) or words.item_tag(v))))
                if norm.count(best) >= 2 and best:
                    s = next(v for v, m in zip(votes, norm) if m == best).strip(" .,:;_=")
                    conf = max(conf, 70)
                elif words.size_mentions(s) or words.pipe_tag(s):
                    s, conf = "?" + s, 60            # looks like a size, but the readings disagree
            if conf >= 40 and re.search(r"[A-Za-z0-9]", s):
                rot, x, y, w, h, _ = row
                x0, y0, x1, y1 = x, y, x + w, y + h
                if rot:                              # turn the box back
                    x0, y0, x1, y1 = y, H - x1, y1, H - x0
                out.append((conf, Text(s, float(x0 * k), float(y0 * k), float(x1 * k), float(y1 * k), -90.0 if rot else 0.0, float(h * k / 0.75), "ocr")))
        return out

    with ThreadPoolExecutor(threads) as ex:
        got = [t for r in ex.map(settle, sheets) for t in r]

    def worth(ct):
        conf, t = ct
        return conf + 25 * bool(words.pipe_tag(t.t) or words.item_tag(t.t)) + 4 * min(len(t.t), 12)
    keep = []
    for c, t in sorted(got, key=worth, reverse=True):
        if not any(_overlap(t, u) > 0.3 for u in keep):
            keep.append(t)
    return keep


def _overlap(a, b):
    w = min(a.x1, b.x1) - max(a.x0, b.x0)
    h = min(a.y1, b.y1) - max(a.y0, b.y0)
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / max(1e-6, min((a.x1 - a.x0) * (a.y1 - a.y0), (b.x1 - b.x0) * (b.y1 - b.y0)))


def image_share(page):
    """How much of the page is covered by pictures, tiled ones included."""
    m = np.zeros((60, 60), bool)
    r = page.rect if page.rotation in (0, 180) else pymupdf.Rect(0, 0, page.rect.height, page.rect.width)
    for i in page.get_image_info():
        x0, y0, x1, y1 = i["bbox"]
        a, b = (int(np.clip(round(v / r.width * 60), 0, 60)) for v in (x0, x1))
        c, d = (int(np.clip(round(v / r.height * 60), 0, 60)) for v in (y0, y1))
        m[c:d, a:b] = True
    return float(m.mean())


def load(page, ocr="auto", threads=2):
    segs, sid, styles = pdf_lines(page)
    texts = pdf_texts(page)
    notes = []
    skew, keep, base = 0.0, None, page
    letters = sum(len(t.t) for t in texts)
    share = image_share(page)
    scan = share > 0.5 and len(segs) < 300 or share > 0.35 and len(segs) < 4000
    if scan:
        kind = "scan"
        notes.append("The drawing on this page is a picture. Pipe was traced from it, so lengths are approximate.")
        skew = find_skew(page)
        if abs(skew) > 0.05:
            keep, base = level(page, skew)
            segs, sid, styles = scan_lines(base)
            c, s = np.cos(np.radians(-skew)), np.sin(np.radians(-skew))
            for t in texts:
                dx, dy = t.c[0] - page.rect.width / 2, t.c[1] - page.rect.height / 2
                mx, my = dx * c - dy * s - dx, dx * s + dy * c - dy
                t.x0, t.x1, t.y0, t.y1 = t.x0 + mx, t.x1 + mx, t.y0 + my, t.y1 + my
            notes.append(f"Picture is crooked by {skew:.2f} degrees; corrected for tracing.")
        else:
            skew = 0.0
            segs, sid, styles = scan_lines(page)
    else:
        kind = "linework" if len(segs) else "no drawing"
    need = ocr == "always" or (ocr == "auto" and letters < 1500 and (scan or len(segs) > 300))
    if need:
        try:
            extra = ocr_texts(base, scan, threads=threads)
            extra = [t for t in extra if not any(_overlap(t, u) > 0.3 for u in texts)]
            if extra:
                notes.append(f"{len(extra)} pieces of lettering were read by OCR and may contain misreads.")
            texts += extra
        except Exception as e:
            notes.append(f"OCR could not run ({type(e).__name__}: {e}). Lettering that is only a picture was not read.")
    out = Page(page.number, page.rect.width, page.rect.height, kind, texts, segs, sid, styles, notes, skew=skew, base=base)
    if share > 0.35 and not scan:
        out.solid = shaded_pipe(page)
        if out.solid:
            notes.append("Pipe on this sheet is drawn as solid coloured bands. It was traced from the picture, and its width was measured.")
    out.doc = keep                          # keeps the levelled picture open
    return out


def shaded_pipe(page, dpi=200):
    """Pipe drawn as solid coloured bands (pictures of a 3D model) -> centrelines with true width.

    Returns [(x0, y0, x1, y1, width, colour name, rgb)] in points. Pale, see-through
    bands are pipe that belongs to another sheet and are left out.
    """
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3].reshape(pix.height, pix.width, 3)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    k = 72 / dpi
    dark = 255 - rgb.min(2)
    strong = (hsv[..., 1] > 115) & (hsv[..., 2] > 60)
    out = []
    for name, lo, hi in (("red", 172, 6), ("orange", 9, 24), ("green", 40, 78), ("cyan", 82, 100), ("blue", 102, 124), ("purple", 125, 150)):
        h = hsv[..., 0]
        m = (strong & ((h >= lo) & (h <= hi) if lo < hi else (h >= lo) | (h <= hi))).astype(np.uint8) * 255
        # solid bands only, not lines or lettering in the same colour
        solid = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        n, lab, st, _ = cv2.connectedComponentsWithStats(solid, connectivity=8)
        big = (np.maximum(st[:, 2], st[:, 3]) >= 24) & (st[:, 4] >= 90)
        big[0] = False
        if not big.any():
            continue
        solid = big[lab].astype(np.uint8) * 255
        ox, oy = max(0, st[big, 0].min() - 9), max(0, st[big, 1].min() - 9)
        solid = solid[oy:(st[big, 1] + st[big, 3]).max() + 9, ox:(st[big, 0] + st[big, 2]).max() + 9]
        H, W = solid.shape
        m = cv2.morphologyEx(solid, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))       # arrows and centre lines drawn over the pipe
        for ang in (0, 90, 45, -45):
            M = cv2.getRotationMatrix2D((W / 2, H / 2), ang, 1.0)
            c, s = abs(M[0, 0]), abs(M[0, 1])
            w2, h2 = int(H * s + W * c), int(H * c + W * s)
            M[0, 2] += w2 / 2 - W / 2
            M[1, 2] += h2 / 2 - H / 2
            r = m if ang == 0 else cv2.warpAffine(m, M, (w2, h2), flags=cv2.INTER_NEAREST)
            inv = cv2.invertAffineTransform(M)
            done = np.zeros_like(r)
            for least in (90, 45, 24):                       # long straight pieces first, then what is left between fittings
                a = cv2.morphologyEx(cv2.subtract(r, done), cv2.MORPH_OPEN, np.ones((1, least), np.uint8))
                n, lab, st, cen = cv2.connectedComponentsWithStats(a, connectivity=4)
                for i in range(1, n):
                    x, y, w, hh, area = st[i]
                    cols = (lab[y:y + hh, x:x + w] == i).sum(0)
                    t = float(np.median(cols))
                    if t < 2.5 or w < 1.6 * t or area < 0.6 * w * t or t > 60:
                        continue
                    ys = (lab[y:y + hh, x:x + w] == i) * np.arange(y, y + hh)[:, None]
                    mid = ys.sum(0) / np.maximum(cols, 1)
                    good = np.abs(cols - t) <= max(1, 0.2 * t)
                    if good.sum() < 0.5 * w:
                        continue
                    xs = np.arange(x, x + w)[good]
                    fit = np.polyfit(xs, mid[good], 1) if len(xs) > 8 else (0, np.median(mid[good]))
                    if abs(fit[0]) > 0.03:
                        continue
                    if t < 14:
                        t = _true_width(dark, inv, xs, fit, t, ox, oy)
                    q = inv @ np.array([[x, x + w], [fit[0] * x + fit[1] + .5, fit[0] * (x + w) + fit[1] + .5], [1, 1]])
                    q += np.array([[ox], [oy]])
                    out.append(tuple(map(float, (*(q[:, 0] * k), *(q[:, 1] * k), t * k))) + (name,))
                    yy = int(round(np.median(mid[good])))
                    done[max(0, int(yy - t / 2 - 2)):int(yy + t / 2 + 3), x:x + w] = 255
    return _tidy(out)


def _true_width(dark, inv, xs, fit, t, ox, oy):
    """Width of a thin band to a fraction of a pixel, outline included."""
    x = xs[np.linspace(0, len(xs) - 1, min(60, len(xs))).astype(int)].astype(float)
    off = np.arange(-t / 2 - 5, t / 2 + 5.01, 0.5)
    X = np.repeat(x[:, None], len(off), 1)
    Y = (fit[0] * x + fit[1])[:, None] + off
    P = inv @ np.vstack([X.ravel(), Y.ravel(), np.ones(X.size)])
    v = cv2.remap(dark, (P[0] + ox).reshape(X.shape).astype(np.float32), (P[1] + oy).reshape(X.shape).astype(np.float32), cv2.INTER_LINEAR).astype(float)
    mid = np.median(v[:, np.abs(off) <= max(0.5, t / 4)], axis=1)
    clear = (v[:, :3].max(1) < 20) & (v[:, -3:].max(1) < 20) & (mid > 60)       # white paper on both sides
    if clear.sum() < 5:
        return t
    full = float(np.median(np.minimum(v[clear] / mid[clear, None], 1).sum(1) * 0.5))
    return max(1.0, full - 2.0)                  # the outline pen (0.72 pt) sits half outside each edge


def _tidy(bands):
    """Join pieces of one pipe across couplings, valves and cleanouts, and drop scraps lying on a longer pipe."""
    keep = []
    for b in sorted(bands, key=lambda b: -np.hypot(b[2] - b[0], b[3] - b[1])):
        x0, y0, x1, y1, t, name = b
        n = np.hypot(x1 - x0, y1 - y0)
        merged = scrap = False
        for i, a in enumerate(keep):
            if a[5] != name:
                continue
            d = np.array([a[2] - a[0], a[3] - a[1]])
            L = np.hypot(*d)
            d = d / L
            s = [(np.array(p) - a[:2]) @ d for p in ((x0, y0), (x1, y1))]
            o = [abs((p[0] - a[0]) * d[1] - (p[1] - a[1]) * d[0]) for p in ((x0, y0), (x1, y1))]
            lo, hi = min(s), max(s)
            if max(o) < 0.35 * a[4] + 0.6 and hi - lo > 0.95 * n and lo < L + 3.5 * a[4] + 6 and hi > -3.5 * a[4] - 6:
                if abs(t - a[4]) < 0.25 * a[4] + 0.4 or n < 3 * a[4]:
                    lo, hi = min(0, lo), max(L, hi)
                    keep[i] = (a[0] + d[0] * lo, a[1] + d[1] * lo, a[0] + d[0] * hi, a[1] + d[1] * hi, a[4], name)
                    merged = True
                    break
            if n < 3 * max(t, a[4]) and np.mean(o) < 0.6 * a[4] and lo > -a[4] and hi < L + a[4]:
                scrap = True                     # hub of a fitting on this pipe
                break
        if not merged and not scrap and n > 2 * t:
            keep.append(b)
    return keep
