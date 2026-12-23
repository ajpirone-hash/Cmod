"""The command itself: corrections, symbol counting, bad files."""
import json
import re

import openpyxl
import pymupdf
import pytest
from make_print import plan, scan_of

from print_reader.cli import main


def test_corrections_and_symbols(tmp_path):
    p = plan(tmp_path / "job.pdf", note="")
    doc = pymupdf.open(p)
    pg = doc[0]
    where = [(300, 1000), (700, 1050), (1150, 950), (1800, 1100), (1900, 400)]
    for x, y in where:
        pg.draw_circle((x, y), 9, width=1)
        pg.draw_line((x - 6, y - 6), (x + 6, y + 6), width=1)
        pg.draw_line((x - 6, y + 6), (x + 6, y - 6), width=1)
    pg.draw_circle((1000, 1100), 9, width=1)                        # looks close, is not the same symbol
    doc.save(tmp_path / "b.pdf")
    out = tmp_path / "out"
    main([str(tmp_path / "b.pdf"), "-o", str(out)])
    first = json.loads((out / "data.json").read_text())["sheets"][0]
    assert all(r["feet"] is None for r in first["runs"])
    tile = next(t for t in first["tiles"] if t["box"][0] + 20 < 300 < t["box"][2] - 20 and t["box"][1] + 20 < 1000 < t["box"][3] - 20)
    k = 200 / 72
    x, y = (300 - tile["box"][0]) * k, (1000 - tile["box"][1]) * k
    st = json.loads((out / "settings.json").read_text())
    st["scales"]["P-101"] = '1/8" = 1\'-0"'
    st["symbols"]["floor drain"] = {"tile": tile["file"], "box": [round(v) for v in (x - 28, y - 28, x + 28, y + 28)]}
    st["line_systems"] = {}
    (out / "settings.json").write_text(json.dumps(st))
    main([str(tmp_path / "b.pdf"), "-o", str(out), "--settings", str(out / "settings.json")])
    again = json.loads((out / "data.json").read_text())["sheets"][0]
    assert sorted((round((s["x0"] + s["x1"]) / 2, -1), round((s["y0"] + s["y1"]) / 2, -1)) for s in again["symbols"]) == sorted(where)
    assert json.loads((out / "settings.json").read_text())["scales"] == st["scales"]        # corrections survive
    wb = openpyxl.load_workbook(out / "takeoff.xlsx")
    rows = [[c for c in r] for r in wb["Summary"].iter_rows(values_only=True)]
    cw = next(r for r in rows if r[0] == "Cold water" and str(r[1]).startswith("3/4"))
    assert any(isinstance(c, (int, float)) and abs(c - 100) < 1 for c in cw)
    for ws in wb:
        for r in ws.iter_rows(values_only=True):
            assert not any(isinstance(c, str) and re.match(r"#(REF|NAME|VALUE|DIV)", c) for c in r)


def test_scan_feet_are_kept_apart(tmp_path):
    p = scan_of(plan(tmp_path / "a.pdf"), tmp_path / "s.pdf")
    out = tmp_path / "out"
    main([str(p), "-o", str(out), "--no-tiles"])
    text = (out / "START_HERE.md").read_text()
    assert "Cold water (scan, check by hand)" in text and "| Cold water |" not in text
    assert "This sheet is a scan" in text


def test_bad_files_get_plain_words(tmp_path):
    for name, make, say in (("none.pdf", None, "No such file"), ("junk.pdf", b"not a pdf", "Cannot open"), ("lock.pdf", "lock", "password")):
        f = tmp_path / name
        if isinstance(make, bytes):
            f.write_bytes(make)
        elif make:
            d = pymupdf.open()
            d.new_page()
            d.save(f, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
        with pytest.raises(SystemExit) as e:
            main([str(f), "-o", str(tmp_path / "o")])
        assert say in str(e.value)
    with pytest.raises(SystemExit) as e:
        main([str(plan(tmp_path / "a.pdf")), "-o", str(tmp_path / "o"), "--sheets", "P-999"])
    assert "P-999" in str(e.value)


def test_drops_need_real_heights(tmp_path):
    p = plan(tmp_path / "job.pdf")
    st = {"verticals": [{"what": "drop to hydrant", "system": "Cold water", "size": "3/4", "from": 52, "to": 44},
                        {"what": "vent through roof", "system": "Vent", "size": "4", "from": 42, "to": None}]}
    (tmp_path / "s.json").write_text(json.dumps(st))
    main([str(p), "-o", str(tmp_path / "out"), "--no-tiles", "--settings", str(tmp_path / "s.json")])
    rows = list(openpyxl.load_workbook(tmp_path / "out/takeoff.xlsx")["Drops and risers"].iter_rows(min_row=2, values_only=True))
    assert [r[5] for r in rows] == [8, "height needed"]
    assert json.loads((tmp_path / "out/settings.json").read_text())["verticals"] == st["verticals"]
    st["verticals"][0]["from"] = "52 ft"
    (tmp_path / "s.json").write_text(json.dumps(st))
    with pytest.raises(SystemExit, match="plain numbers"):
        main([str(p), "-o", str(tmp_path / "out2"), "--settings", str(tmp_path / "s.json")])
