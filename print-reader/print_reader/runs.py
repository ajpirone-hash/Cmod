"""Turn loose strokes into pipe runs.

strokes -> straight lines (dashes closed up) -> centrelines (double-line pipe
folded to one) -> joined at corners and tees -> runs from fitting to fitting.
"""
import math
from dataclasses import dataclass, field

import numpy as np

MAX_DASH_GAP = 9.0


@dataclass
class Line:
    x0: float
    y0: float
    x1: float
    y1: float
    style: int
    dash: str = "solid"
    pair: float = 0.0        # gap between the two edges when drawn double

    @property
    def length(self):
        return math.hypot(self.x1 - self.x0, self.y1 - self.y0)


@dataclass
class Run:
    lines: list
    net: int = 0
    size: str = None
    system: str = None
    size_src: str = ""
    system_src: str = ""
    notes: list = field(default_factory=list)

    @property
    def length(self):
        return sum(l.length for l in self.lines)

    @property
    def mid(self):
        l = max(self.lines, key=lambda l: l.length)
        return (l.x0 + l.x1) / 2, (l.y0 + l.y1) / 2

    @property
    def style(self):
        return max(self.lines, key=lambda l: l.length).style


def _dash_name(on, off):
    if len(on) < 3:
        return "solid" if sum(off) < 0.08 * (sum(on) + sum(off)) else "broken"
    longest = max(on)
    dots = [o < 0.45 * longest for o in on]
    if sum(off) < 0.05 * sum(on):
        return "solid"
    if not any(dots) or sum(dots) < 0.2 * len(on):
        return "dashed"
    groups, cur = [], 0
    for d in dots:
        if d:
            cur += 1
        elif cur:
            groups.append(cur)
            cur = 0
    k = int(np.median(groups)) if groups else 1
    return f"dash-{min(k, 3)} dot" + ("s" if k > 1 else "")


def straighten(segs, style, texts=(), rho_tol=0.45, max_gap=MAX_DASH_GAP):
    """Merge strokes that lie on one straight line, closing dash and label gaps."""
    if not len(segs):
        return []
    dx, dy = segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1]
    keep = np.hypot(dx, dy) > 0.15
    segs, dx, dy = segs[keep], dx[keep], dy[keep]
    if not len(segs):
        return []
    th = np.degrees(np.arctan2(dy, dx)) % 180
    bucket = np.round(th).astype(int) % 180
    a = np.radians(bucket)
    ux, uy = np.cos(a), np.sin(a)
    mx, my = (segs[:, 0] + segs[:, 2]) / 2, (segs[:, 1] + segs[:, 3]) / 2
    rho = -mx * uy + my * ux
    ta, tb = segs[:, 0] * ux + segs[:, 1] * uy, segs[:, 2] * ux + segs[:, 3] * uy
    t0, t1 = np.minimum(ta, tb), np.maximum(ta, tb)
    boxes = np.array([(t.x0, t.y0, t.x1, t.y1) for t in texts if len(t.t) <= 14], float).reshape(-1, 4)
    out = []
    order = np.lexsort((rho, bucket))
    b, r = bucket[order], rho[order]
    cuts = np.flatnonzero((np.diff(b) != 0) | (np.diff(r) > rho_tol)) + 1
    for g in np.split(order, cuts):
        g = g[np.argsort(t0[g])]
        c, s = ux[g[0]], uy[g[0]]
        w = np.maximum(t1[g] - t0[g], 1e-6)
        rr = float((rho[g] * w).sum() / w.sum())

        def emit(a0, a1, on, off):
            out.append(Line(a0 * c - rr * s, a0 * s + rr * c, a1 * c - rr * s, a1 * s + rr * c, style, _dash_name(on, off)))

        lo, hi, on, off, piece = t0[g[0]], t1[g[0]], [], [], t0[g[0]]
        for i in g[1:]:
            gap = t0[i] - hi
            if gap > max_gap and gap < 90 and len(boxes):
                # a label sitting in the line: '--- 3" V ---'
                q = np.array([(hi + t0[i]) / 2 * c - rr * s, (hi + t0[i]) / 2 * s + rr * c])
                hit = (boxes[:, 0] - 2 < q[0]) & (q[0] < boxes[:, 2] + 2) & (boxes[:, 1] - 2 < q[1]) & (q[1] < boxes[:, 3] + 2)
                if hit.any():
                    bx = boxes[hit][0]
                    span = abs((bx[2] - bx[0]) * c) + abs((bx[3] - bx[1]) * s)
                    if gap < span + 2 * max_gap:
                        gap = 0.0
                        on.append(hi - piece)
                        piece = t0[i]
                        hi = t0[i]
            if gap > max_gap:
                emit(lo, hi, on + [hi - piece], off)
                lo, on, off, piece = t0[i], [], [], t0[i]
                hi = t1[i]
                continue
            if gap > 0.3:
                on.append(hi - piece)
                off.append(gap)
                piece = t0[i]
            hi = max(hi, t1[i])
        emit(lo, hi, on + [hi - piece], off)
    return out


def _arrays(lines):
    p = np.array([(l.x0, l.y0, l.x1, l.y1) for l in lines], float).reshape(-1, 4)
    d = p[:, 2:] - p[:, :2]
    n = np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)
    return p, d / n[:, None], n


def fold_pairs(lines, max_sep, pt_per_in=None):
    """Pipe drawn as two edges -> one centreline. Returns (lines, is_double).

    Only folds when most of the long lines have a twin with matching ends, so
    two real pipes side by side on a single-line drawing stay two pipes.
    """
    if len(lines) < 2:
        return lines, False
    p, u, n = _arrays(lines)
    order = np.argsort(-n)
    cand = []
    for i in order:
        if n[i] < 4:
            continue
        par = np.abs(u[i, 0] * u[:, 1] - u[i, 1] * u[:, 0]) < 0.02
        rel = (p[:, :2] + p[:, 2:]) / 2 - p[i, :2]
        off = rel[:, 0] * -u[i, 1] + rel[:, 1] * u[i, 0]
        sep = np.abs(off)
        js = np.flatnonzero(par & (sep > 0.35) & (sep <= max_sep) & (n >= 3))
        for j in js:
            if j == i:
                continue
            ta = sorted(((p[j, :2] - p[i, :2]) @ u[i], (p[j, 2:] - p[i, :2]) @ u[i]))
            tol = 1.6 * sep[j] + 2.0
            over = min(ta[1], n[i]) - max(ta[0], 0)
            if over < 3:
                continue
            twin = abs(ta[0]) <= tol and abs(ta[1] - n[i]) <= tol and over > 0.5 * max(n[i], n[j])
            cand.append((sep[j], i, j, twin, over))
    # On real sets, double-line pipe has 73% or more of its length covered by a
    # facing edge; single-line pipe, even in busy corridors, 60% or less.
    long = [i for i in range(len(lines)) if n[i] >= 18]
    if len(long) < 2:
        return lines, False
    facing, twins = {i: [] for i in long}, set()
    for s, i, j, twin, over in cand:
        for a, b in ((i, j), (j, i)):
            if a in facing:
                facing[a].append(sorted(((p[b, :2] - p[a, :2]) @ u[a], (p[b, 2:] - p[a, :2]) @ u[a])))
        twins |= {i, j} if twin else set()
    total = sum(n[i] for i in long)
    covered = 0.0
    for i, spans in facing.items():
        end = 0.0
        for x, y in sorted(spans):
            x, y = max(x, end), min(y, n[i])
            if y > x:
                covered += y - x
                end = y
    if covered < 0.7 * total or sum(n[i] for i in long if i in twins) < 0.3 * total:
        return lines, False
    # Match edges stretch by stretch: tees break the near edge while the far edge runs on.
    free = {i: [(0.0, float(n[i]))] for i in range(len(lines))}

    def take(i, a0, a1):
        out = []
        for x, y in free[i]:
            if a1 <= x or a0 >= y:
                out.append((x, y))
            else:
                out += [q for q in ((x, a0), (a1, y)) if q[1] - q[0] > 0.5]
        free[i] = out

    got = []
    for s, i, j, twin, over in sorted(cand, key=lambda c: c[0]):
        ti = sorted(((p[j, :2] - p[i, :2]) @ u[i], (p[j, 2:] - p[i, :2]) @ u[i]))
        flip = u[i] @ u[j] < 0
        at_j = float((p[i, :2] - p[j, :2]) @ u[j])
        nrm = np.array([-u[i, 1], u[i, 0]])
        off = float(((p[j, :2] + p[j, 2:]) / 2 - p[i, :2]) @ nrm)
        for x, y in list(free[i]):
            x, y = max(x, ti[0]), min(y, ti[1])
            if y - x < 3:
                continue
            jx, jy = sorted((at_j - x, at_j - y) if flip else (at_j + x, at_j + y))
            for fx, fy in list(free[j]):
                lo, hi = max(jx, fx), min(jy, fy)
                if hi - lo < max(3, 1.2 * s):
                    continue
                a0, a1 = sorted((at_j - lo, at_j - hi) if flip else (lo - at_j, hi - at_j))
                take(i, a0, a1)
                take(j, lo, hi)
                q0, q1 = p[i, :2] + u[i] * a0 + nrm * off / 2, p[i, :2] + u[i] * a1 + nrm * off / 2
                got.append(Line(*map(float, (*q0, *q1)), lines[i].style, lines[i].dash, pair=float(s)))
    out = []
    if got:
        gp, gu, gn = _arrays(got)
        for l in straighten(gp, got[0].style, rho_tol=0.5):      # close the gaps left at tees
            d = np.array([l.x1 - l.x0, l.y1 - l.y0]) / max(l.length, 1e-9)
            rel = (gp[:, :2] + gp[:, 2:]) / 2 - np.array([l.x0, l.y0])
            on = (np.abs(rel[:, 0] * d[1] - rel[:, 1] * d[0]) < 0.6) & (np.abs(gu @ d) > 0.99) & (rel @ d > -1) & (rel @ d < l.length + 1)
            k = np.flatnonzero(on)
            if len(k):
                order2 = k[np.argsort([got[i].pair for i in k])]
                w = np.cumsum(gn[order2])
                l.pair = got[int(order2[np.searchsorted(w, w[-1] / 2)])].pair
                l.dash = got[int(k[np.argmax(gn[k])])].dash
            out.append(l)
    # Single leftovers are fitting edges and valve outlines. Keep only real lengths
    # that no centreline already runs through.
    usual = float(np.median([l.pair for l in out])) if out else 0.0
    for i in order:
        for x, y in free[i]:
            if y - x < 18:
                continue
            c = p[i, :2] + u[i] * (x + y) / 2
            if out:
                q, v, m = _arrays(out)
                rel = c - q[:, :2]
                along, off = (rel * v).sum(1), np.abs(rel[:, 0] * v[:, 1] - rel[:, 1] * v[:, 0])
                par = np.abs(u[i, 0] * v[:, 1] - u[i, 1] * v[:, 0]) < 0.03
                width = np.array([l.pair or 1.7 * usual for l in out])
                if (par & (off < 0.8 * width + 0.4) & (along > -2) & (along < m + 2)).any():
                    continue
            a, b = p[i, :2] + u[i] * x, p[i, :2] + u[i] * y
            out.append(Line(*map(float, (*a, *b)), lines[i].style, lines[i].dash))
    return out, True


def join(lines, tol=4.0):
    """Join ends into corners and tees and cut into runs. A plain crossing never joins."""
    if not lines:
        return []
    p, u, n = _arrays(lines)
    N = len(lines)
    tols = np.array([max(tol, 1.7 * l.pair + 3) for l in lines])
    cuts = [dict() for _ in range(N)]            # position along line -> node id
    ends = [[0.0, float(n[i])] for i in range(N)]
    nodes = []

    def node(x, y):
        for k, (a, b) in enumerate(nodes):
            if abs(a - x) < 1.5 and abs(b - y) < 1.5:
                return k
        nodes.append((x, y))
        return len(nodes) - 1

    joins = []
    for i in range(N):
        cr = u[i, 0] * u[:, 1] - u[i, 1] * u[:, 0]
        rel = p[:, :2] - p[i, :2]
        with np.errstate(divide="ignore", invalid="ignore"):
            ti = (rel[:, 0] * u[:, 1] - rel[:, 1] * u[:, 0]) / cr
            tj = (rel[:, 0] * u[i, 1] - rel[:, 1] * u[i, 0]) / cr
        T = np.maximum(tols[i], tols)
        ok = (np.abs(cr) > 0.15) & (ti > -T) & (ti < n[i] + T) & (tj > -T) & (tj < n + T)
        for j in np.flatnonzero(ok):
            if j <= i:
                continue
            t = T[j]
            ei = min(abs(ti[j]), abs(ti[j] - n[i])) <= min(t, 0.5 * n[i] + 1)
            ej = min(abs(tj[j]), abs(tj[j] - n[j])) <= min(t, 0.5 * n[j] + 1)
            if ei or ej:
                joins.append((i, int(j), float(ti[j]), float(tj[j]), ei, ej))
    # straight continuation (reducer, valve) end to end
    for i, j, a, b, ei, ej in joins:
        x, y = p[i, :2] + u[i] * a
        k = node(float(x), float(y))
        for q, s, e in ((i, a, ei), (j, b, ej)):
            if e:
                s2 = 0 if abs(s) <= abs(s - n[q]) else 1
                ends[q][s2] = min(ends[q][s2], s) if s2 == 0 else max(ends[q][s2], s)
            cuts[q][s] = k
    pieces = []                                  # (line, nodeA, nodeB)
    for i, l in enumerate(lines):
        pos = sorted(cuts[i].items())
        marks = [(ends[i][0], None)] + pos + [(ends[i][1], None)]
        clean = [marks[0]]
        for s, k in marks[1:]:
            if s - clean[-1][0] < 0.75:
                if clean[-1][1] is None:
                    clean[-1] = (clean[-1][0], k)
                elif k is not None and k != clean[-1][1]:
                    cuts_alias(nodes, clean[-1][1], k, pieces)
                continue
            clean.append((s, k))
        for (s0, k0), (s1, k1) in zip(clean, clean[1:]):
            a, b = p[i, :2] + u[i] * s0, p[i, :2] + u[i] * s1
            if k0 is None:
                k0 = node(float(a[0]), float(a[1]))
            if k1 is None:
                k1 = node(float(b[0]), float(b[1]))
            pieces.append((Line(*map(float, (*a, *b)), l.style, l.dash, l.pair), k0, k1))
    touch = {}
    for e, (_, a, b) in enumerate(pieces):
        touch.setdefault(a, []).append(e)
        touch.setdefault(b, []).append(e)
    # connected networks
    net = list(range(len(pieces)))

    def root(par, x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    run = list(range(len(pieces)))
    for es in touch.values():
        for e in es[1:]:
            net[root(net, e)] = root(net, es[0])
        if len(es) == 2:                         # an elbow or straight joint: same run
            run[root(run, es[1])] = root(run, es[0])
    groups = {}
    for e in range(len(pieces)):
        groups.setdefault(root(run, e), []).append(e)
    names = {}
    return [Run([pieces[e][0] for e in es], net=names.setdefault(root(net, es[0]), len(names)))
            for es in groups.values()]


def cuts_alias(nodes, a, b, pieces):
    """Two joints on top of each other are one fitting."""
    for i, (l, x, y) in enumerate(pieces):
        pieces[i] = (l, a if x == b else x, a if y == b else y)
    nodes[b] = nodes[a]


def distance(lines, x, y):
    """Distance from a point to each line, and whether it falls within its span."""
    p, u, n = _arrays(lines)
    rel = np.array([x, y]) - p[:, :2]
    t = rel[:, 0] * u[:, 0] + rel[:, 1] * u[:, 1]
    tc = np.clip(t, 0, n)
    q = p[:, :2] + u * tc[:, None]
    return np.hypot(q[:, 0] - x, q[:, 1] - y), t, n, u
