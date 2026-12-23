"""The command: python -m print_reader prints.pdf"""
import argparse
import json
import multiprocessing
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pymupdf

from . import page as P, report, sheet as S, takeoff, words as W

STARTER = {"verticals": [], "scales": {}, "pipe_lines": [], "ignore_lines": [], "line_systems": {}, "systems": {}, "symbols": {}}


def label(args):
    """Quick pass: sheet number, title, scales."""
    path, i, ocr, threads = args
    pg = pymupdf.open(path)[i]
    texts = P.pdf_texts(pg)
    page = P.Page(i, pg.rect.width, pg.rect.height, "", texts, None, None, None)
    num, nt = S.number(page, pg.get_label() or "")
    picture = P.image_share(pg) > 0.5
    if not num and ocr != "never" and (picture or len(pg.get_cdrawings()) > 300):
        try:
            page.texts = texts + P.ocr_texts(pg, True, threads=threads, title_only=True)
            num, nt = S.number(page)
        except Exception:
            pass
    return {"index": i, "w": round(pg.rect.width, 1), "h": round(pg.rect.height, 1), "number": num or f"page {i + 1}", "title": (ttl := S.title(page, num, nt)), "kind": "scan" if picture else "linework",
            "views": [{"title": v.title, "scale": W.scale_name(v.scale), "check": "not read", "detail": "", "measure": False} for v in S.views(page, ttl, num)],
            "notes": [], "detail": False,
            "plumbing": not texts or any(re.search(r"PLUMB|SANITARY|\bWASTE\b|DOMESTIC|WATER CLOSET|\bGAS\b", t.t, re.I) for t in page.texts)}


def run(a):
    return takeoff.read(*a)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="print_reader", description="Get PDF blueprints ready for a takeoff.")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("-o", "--out", type=Path, help="output folder (default: <pdf name>-reader-output)")
    ap.add_argument("--sheets", help="only these, by sheet number or page: P-101,P-102 or 3,4 (default: the P sheets)")
    ap.add_argument("--all", action="store_true", help="read every sheet in detail, not just plumbing")
    ap.add_argument("--settings", type=Path, help="settings.json from an earlier run, with your corrections")
    ap.add_argument("--ocr", choices=["auto", "always", "never"], default="auto")
    ap.add_argument("--no-tiles", action="store_true", help="skip the zoomed-in pictures")
    a = ap.parse_args(argv)
    t0 = time.time()
    if not a.pdf.is_file():
        sys.exit(f"No such file: {a.pdf}")
    out = a.out or a.pdf.with_name(a.pdf.stem + "-reader-output")
    out.mkdir(parents=True, exist_ok=True)
    settings = dict(STARTER)
    if a.settings:
        settings.update(json.loads(a.settings.read_text(encoding="utf-8")))
        bad = set(settings) - set(STARTER)
        if bad:
            sys.exit(f"settings.json has names this tool does not know: {', '.join(sorted(bad))}")
        try:
            report.verticals(settings["verticals"])
        except ValueError as e:
            sys.exit(f"settings.json: {e}")
        for n, w in settings["symbols"].items():
            w["image"] = str((a.settings.parent / "tiles" / w["tile"]).resolve())
    try:
        doc = pymupdf.open(a.pdf)
    except Exception as e:
        sys.exit(f"Cannot open {a.pdf}: {e}")
    if doc.needs_pass:
        sys.exit("This PDF is locked with a password. Save an unlocked copy first.")
    n = len(doc)
    cpu = os.cpu_count() or 2
    workers = max(1, min(cpu, n))
    with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("spawn")) as ex:
        every = list(ex.map(label, [(a.pdf, i, a.ocr, 1) for i in range(n)]))
        if a.sheets:
            want = {w.strip().upper() for w in a.sheets.split(",")}
            pick = [s for s in every if s["number"].upper() in want or str(s["index"] + 1) in want]
            lost = want - {s["number"].upper() for s in pick} - {str(s["index"] + 1) for s in pick}
            if lost:
                sys.exit(f"Not in this set: {', '.join(sorted(lost))}. Found: {', '.join(s['number'] for s in every)}")
        else:
            pick = [s for s in every if re.match(r"(\d{1,3}-?)?P[A-Z]?[- ]?\d", s["number"]) or (s["number"].startswith("page ") and s["plumbing"])]
            left = [s for s in every if s["number"].startswith("page ") and not s["plumbing"]]
            if left:
                print("Skipped, no sheet number and nothing about plumbing: " + ", ".join(s["number"] for s in left))
            if a.all or not pick:
                pick = every
        print(f"{n} pages. Reading {len(pick)} in detail: {', '.join(s['number'] for s in pick)}", flush=True)
        dup = len({s["number"] for s in pick}) < len(pick)
        jobs = [(a.pdf, s["index"], {"ocr": a.ocr, "threads": max(1, cpu // min(len(pick), workers)), "settings": settings, "out": out,
                                     "tiles": not a.no_tiles, "prefix": f"p{s['index'] + 1}_" if dup else ""}) for s in pick]
        sheets = []
        for r in ex.map(run, jobs):
            r["detail"] = True
            if dup:                           # two sheets share a number: keep their pipe apart
                for q in r["runs"]:
                    q["id"] = f"p{r['index'] + 1}_{q['id']}"
            sheets.append(r)
            print(f"  {r['number']}: {len(r['runs'])} pipe runs, {len(r['items'])} tags, {len(r['tables'])} schedules, {r['seconds']} s", flush=True)
    full = {s["index"]: s for s in sheets}
    every = [full.get(s["index"], s) for s in every]
    report.workbook(sheets, every, out / "takeoff.xlsx", settings["verticals"])
    colors = report.markup(a.pdf, sheets, out / "marked-up.pdf")
    keep = {k: v for k, v in settings.items()}
    keep["symbols"] = {n: {k: v for k, v in w.items() if k != "image"} for n, w in settings["symbols"].items()}
    (out / "settings.json").write_text(json.dumps(keep, indent=2), encoding="utf-8")
    files = [("takeoff.xlsx", "quantities, counts, risers, schedules and questions"),
             ("marked-up.pdf", "copy of the prints with everything counted highlighted; dashed means no size tag. Colors: "
              + ", ".join(f"{k} #" + "".join(f"{round(c * 255):02x}" for c in v) for k, v in colors.items())),
             ("tiles/", "zoomed-in pictures of each sheet, named sheet_row_column"),
             ("data.json", "everything above with positions, for programs"),
             ("settings.json", "corrections; edit and run again with --settings")]
    report.start_here(sheets, every, out / "START_HERE.md", files, settings["verticals"])
    report.data(sheets, every, out / "data.json")
    print(f"Done in {time.time() - t0:.0f} s. Open {out / 'START_HERE.md'}")

