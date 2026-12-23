"""Draws small plumbing prints whose lengths and counts are known exactly."""
import pymupdf

FT = 72 / 8          # points per foot at 1/8" = 1'-0"
OD = {"3/4": .875, "2": 2.4, "4": 4.5}


def plan(path, double=False, rotate=0, note='1/8" = 1\'-0"', shrink=1.0, dims=True, title="FIRST FLOOR PLUMBING PLAN"):
    doc = pymupdf.open()
    pg = doc.new_page(width=36 * 72, height=24 * 72)
    sh = pg.new_shape()

    def line(x0, y0, x1, y1, w=1.2, c=(0, 0, 0), dash=None):
        sh.draw_line((x0, y0), (x1, y1))
        sh.finish(width=w, color=c, dashes=dash, closePath=False)

    def pipe(x0, y0, x1, y1, size):
        if not double:
            return line(x0, y0, x1, y1)
        h = OD[size] / 12 * FT / 2
        if y0 == y1:
            line(x0, y0 - h, x1, y0 - h), line(x0, y0 + h, x1, y0 + h)
        else:
            line(x0 - h, y0, x0 - h, y1), line(x0 + h, y0, x0 + h, y1)

    def text(x, y, s, size=9, turn=0):
        pg.insert_text((x, y), s, fontsize=size, rotate=turn)

    line(30, 30, 2562, 30, 2), line(30, 1698, 2562, 1698, 2), line(30, 30, 30, 1698, 2), line(2562, 30, 2562, 1698, 2)
    line(2300, 30, 2300, 1698, 2)
    for y in range(300, 1300, 90):                                   # gray walls behind the pipe
        line(250, y, 2000, y, .5, (.7, .7, .7))
    # cold water: 100 ft of 3/4" main, then a 40 ft 2" branch down from its middle
    pipe(400, 500, 400 + 100 * FT, 500, "3/4")
    pipe(400 + 50 * FT, 500, 400 + 50 * FT, 500 + 40 * FT, "2")
    text(500, 494, '3/4" CW')
    text(1000, 494, '3/4" CW')
    text(400 + 50 * FT - 5, 640, '2" CW', turn=90)
    # waste: 60 ft of 4", crossing under nothing, tagged by a leader
    pipe(1500, 700, 1500, 700 + 60 * FT, "4")
    text(1560, 900, '4" SAN')
    line(1558, 897, 1545, 897, .4), line(1545, 897, 1500, 930, .4)
    # a 20 ft pipe nobody tagged, joined to the waste by nothing: must never get a size
    pipe(1700, 700, 1700, 700 + 20 * FT, "2")
    # vent crossing the cold water branch: a crossing is not a tee
    pipe(600, 700, 600 + 60 * FT, 700, "2")
    text(660, 694, '2" V')
    text(1030, 694, '2" V')
    for i, (x, y) in enumerate(((450, 1200), (650, 1200), (850, 1200))):
        text(x, y, "WC-1")
    text(1100, 1200, '4" FCO')
    text(1300, 1200, '2" CW UP')
    if dims:
        for k, ft in enumerate((20, 35, 50)):
            y = 1330 + 30 * k
            line(400, y, 400 + ft * FT, y, .3)
            text(400 + ft * FT / 2 - 10, y - 3, f"{ft}'-0\"")
    text(900, 1500, title, 16)
    text(900, 1520, note, 9)
    text(2340, 1540, "PLUMBING PLAN", 14)
    text(2340, 1660, "P-101", 34)
    # schedule
    x, y = 1700, 1300
    rows = [("MARK", "FIXTURE", "CW", "WASTE"), ("WC-1", "WATER CLOSET", '1"', '4"'), ("L-1", "LAVATORY", '1/2"', '2"')]
    cols = [0, 70, 220, 290, 360]
    text(x + 60, y - 8, "PLUMBING FIXTURE SCHEDULE", 11)
    for r in range(4):
        line(x, y + 22 * r, x + 360, y + 22 * r, .8)
    for c in cols:
        line(x + c, y, x + c, y + 66, .8)
    for r, row in enumerate(rows):
        for c, s in enumerate(row):
            text(x + cols[c] + 5, y + 22 * r + 15, s, 9)
    sh.commit()
    if shrink != 1:
        out = pymupdf.open()
        q = out.new_page(width=36 * 72, height=24 * 72)
        q.show_pdf_page(pymupdf.Rect(0, 0, 36 * 72 * shrink, 24 * 72 * shrink), doc, 0)
        doc = out
    if rotate:
        # same sheet, saved sideways and turned back by the viewer
        out = pymupdf.open()
        q = out.new_page(width=24 * 72, height=36 * 72)
        q.show_pdf_page(q.rect, doc, 0, rotate=rotate)
        q.set_rotation(rotate)
        doc = out
    doc.save(path)
    return path


def scan_of(src, path, dpi=200, tilt=0.0):
    """Print it and scan it: nothing but a picture, optionally crooked."""
    s = pymupdf.open(src)[0]
    out = pymupdf.open()
    pg = out.new_page(width=s.rect.width, height=s.rect.height)
    pix = s.get_pixmap(dpi=dpi)
    if tilt:
        import cv2
        import numpy as np
        a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
        m = cv2.getRotationMatrix2D((pix.width / 2, pix.height / 2), tilt, 1)
        a = cv2.warpAffine(a, m, (pix.width, pix.height), borderValue=(255, 255, 255), flags=cv2.INTER_AREA)
        pg.insert_image(pg.rect, stream=cv2.imencode(".png", a[..., ::-1])[1].tobytes())
    else:
        pg.insert_image(pg.rect, pixmap=pix)
    out.save(path)
    return path
