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


TEXT_LAYER = re.compile(r"TEXT|ANNO|NOTE|TITL|TTLB|LEGN|SYM", re.I)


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
    ok &= ~(flat & (n > 14))
    for i in np.unique(sid[ok]):
        px = np.round(segs[ok & (sid == i)] * k).astype(np.int32).reshape(-1, 2, 2)
        cv2.polylines(img, list(px), False, 255, PEN)
    return img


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
                    rows.append((rot, x, y, w, h, img[y:y + h, x:x + w]))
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
    out.doc = keep                          # keeps the levelled picture open
    return out
