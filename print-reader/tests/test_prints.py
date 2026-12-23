"""Whole-sheet checks against prints whose real quantities are known."""
from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest
from make_print import plan, scan_of, shaded

from print_reader import takeoff
from print_reader.cli import main

TRUTH = {("Cold water", "3/4"): 100, ("Cold water", "2"): 40, ("Sanitary waste", "4"): 60, ("Vent", "2"): 60}


def read(path, tmp_path, **settings):
    return takeoff.read(str(path), 0, {"ocr": "auto", "threads": 2, "settings": settings, "out": tmp_path, "tiles": False, "prefix": ""})


def feet(s):
    t = {}
    for r in s["runs"]:
        k = (r["system"], r["size"])
        t[k] = t.get(k, 0) + (r["feet"] or 0)
    return t


def right(s, tol):
    f = feet(s)
    for k, v in TRUTH.items():
        assert f.get(k, 0) == pytest.approx(v, abs=tol), (k, f)
    assert set(k for k in f if k[1]) == set(TRUTH), f


@pytest.mark.parametrize("double", [False, True])
@pytest.mark.parametrize("rotate", [0, 90, 270])
def test_linework_lengths(tmp_path, double, rotate):
    s = read(plan(tmp_path / "a.pdf", double, rotate), tmp_path)
    assert (s["number"], s["kind"], s["views"][0]["scale"], s["views"][0]["check"]) == ("P-101", "linework", '1/8" = 1\'-0"', "checks out")
    right(s, 0.6)
    assert sum(r["feet"] for r in s["runs"] if not r["size"]) == pytest.approx(20, abs=0.6)      # the untagged pipe is reported, unsized


@pytest.mark.parametrize("double,tilt", [(False, 0), (False, 0.6), (False, -1.1)])
def test_scan_lengths(tmp_path, double, tilt):
    s = read(scan_of(plan(tmp_path / "a.pdf", double), tmp_path / "s.pdf", tilt=tilt), tmp_path)
    assert (s["number"], s["kind"]) == ("P-101", "scan")
    right(s, 2.0)


def test_counts_and_schedule(tmp_path):
    s = read(plan(tmp_path / "a.pdf"), tmp_path)
    assert sorted((i["name"], i["size"]) for i in s["items"]) == [("FCO", "4")] + [("WC-1", None)] * 3
    assert [r["text"] for r in s["risers"]] == ['2" CW UP']
    (t,) = s["tables"]
    assert t["name"] == "PLUMBING FIXTURE SCHEDULE"
    assert t["cells"][1] == ["WC-1", "WATER CLOSET", '1"', '4"']


def test_resized_print_is_caught(tmp_path):
    s = read(plan(tmp_path / "a.pdf", shrink=0.5), tmp_path)
    assert s["views"][0]["check"] == "MISMATCH"
    assert any("Scale problem" in q for q in s["questions"])


def test_wrong_scale_caught_by_pipe_width(tmp_path):
    p = plan(tmp_path / "a.pdf", True, note='1/4" = 1\'-0"', dims=False)
    assert read(p, tmp_path)["views"][0]["check"] == "MISMATCH"


def test_no_scale_means_no_lengths(tmp_path):
    s = read(plan(tmp_path / "a.pdf", note=""), tmp_path)
    assert s["runs"] and all(r["feet"] is None for r in s["runs"])
    s = read(plan(tmp_path / "a.pdf", note=""), tmp_path, scales={"P-101": "1/8"})
    right(s, 0.6)


def test_risers_are_not_measured(tmp_path):
    s = read(plan(tmp_path / "a.pdf", title="WATER RISER DIAGRAM"), tmp_path)
    assert not s["runs"]


def test_command_leaves_original_alone_and_counts_symbols(tmp_path):
    p = plan(tmp_path / "job.pdf")
    before = p.read_bytes()
    out = tmp_path / "out"
    main([str(p), "-o", str(out)])
    assert p.read_bytes() == before
    for f in ("START_HERE.md", "takeoff.xlsx", "marked-up.pdf", "data.json", "settings.json"):
        assert (out / f).stat().st_size
    assert list((out / "tiles").glob("P-101_r*c*.png"))
    assert "| Cold water | 3/4\" | 100 |" in (out / "START_HERE.md").read_text()
    assert len(pymupdf.open(out / "marked-up.pdf")) == 1


def test_sizes_that_make_no_sense_are_not_used(tmp_path):
    p = plan(tmp_path / "a.pdf")
    doc = pymupdf.open(p)
    pg = doc[0]
    pg.draw_line((1200, 1000), (1400, 1000), width=1.2)
    pg.insert_text((1250, 994), '3/4" V', fontsize=9)
    doc.save(tmp_path / "b.pdf")
    s = read(tmp_path / "b.pdf", tmp_path)
    assert not [r for r in s["runs"] if r["system"] == "Vent" and r["size"] == "3/4"]
    assert any("too small for vent" in q for q in s["questions"])


def test_isometric_sheet_and_unscaled_3d_view_are_not_measured(tmp_path):
    p = plan(tmp_path / "a.pdf")
    doc = pymupdf.open(p)
    pg = doc[0]
    pg.insert_text((875, 1500), "1", fontsize=9), pg.insert_text((868, 1512), "P-101", fontsize=7)
    pg.insert_text((1500, 780), "BATHROOM GROUP 3D", fontsize=16), pg.insert_text((1468, 790), "P-101", fontsize=7)
    pg.draw_line((1450, 740), (1700, 740), width=1.2)
    doc.save(tmp_path / "b.pdf")
    s = read(tmp_path / "b.pdf", tmp_path)
    assert not [r for r in s["runs"] if any(abs(q[1] - 740) < 1 and abs(q[3] - 740) < 1 for q in r["segs"])]


def test_legend_samples_are_not_pipe(tmp_path):
    p = plan(tmp_path / "a.pdf")
    doc = pymupdf.open(p)
    pg = doc[0]
    pg.insert_text((1900, 420), "PIPING LEGEND", fontsize=12)
    for i, s in enumerate(("COLD WATER", "HOT WATER", "SANITARY", "VENT", "STORM")):
        pg.draw_line((1820, 440 + 20 * i), (1890, 440 + 20 * i), width=1.2)
        pg.insert_text((1900, 443 + 20 * i), s, fontsize=9)
        pg.insert_text((1840, 438 + 20 * i), '2" CW', fontsize=7)
    doc.save(tmp_path / "b.pdf")
    right(read(tmp_path / "b.pdf", tmp_path), 0.6)


def test_room_numbers_do_not_make_views(tmp_path):
    p = plan(tmp_path / "a.pdf")
    doc = pymupdf.open(p)
    doc[0].insert_text((560, 760), "A115", fontsize=9), doc[0].insert_text((590, 760), "STORAGE ROOM", fontsize=16)
    doc.save(tmp_path / "b.pdf")
    right(read(tmp_path / "b.pdf", tmp_path), 0.6)


def test_pipe_in_a_shaded_model_picture(tmp_path):
    s = read(shaded(tmp_path / "a.pdf"), tmp_path)
    assert s["number"] == "50-P-1.0"                             # the area number keeps sheets apart
    assert (s["views"][0]["scale"], s["views"][0]["check"]) == ('1/4" = 1\'-0"', "checks out")
    f = feet(s)
    assert f[("Sanitary waste", "6")] == pytest.approx(40, abs=0.7)
    assert f[("Pumped discharge", "2")] == pytest.approx(50, abs=0.7)
    assert f[("Cold water", "2")] == pytest.approx(30, abs=0.7)
    # the untagged small line is measured, but gets no size from its width; pale pipe and the fixture are left out
    assert sum(v for (_, z), v in f.items() if not z) == pytest.approx(20, abs=0.7)
    assert all(r["drawn"] is None for r in s["runs"] if not r["size"])
    assert set(z for _, z in f) == {"6", "2", None}
