"""Task in, checked result out, the way another AI would use it."""
import json
import shutil

import pymupdf
import pytest
from make_print import FT, plan

from print_reader import agent


def go(capsys, *a):
    try:
        agent.main([str(x) for x in a])
        code = 0
    except SystemExit as e:
        code = e.code
    return code, json.loads(capsys.readouterr().out)          # stdout is always one JSON answer


@pytest.fixture(scope="module")
def started(tmp_path_factory):
    """The slow read happens once. Every test gets its own copy of the result."""
    tmp_path = tmp_path_factory.mktemp("job")
    plan(tmp_path / "job.pdf")
    doc = pymupdf.open(tmp_path / "job.pdf")
    iso = pymupdf.open(plan(tmp_path / "iso.pdf", title="PLUMBING PIPING ISOMETRIC", note="SCALE: NONE", dims=False))
    doc.insert_pdf(iso)
    doc.save(tmp_path / "set.pdf")
    task = {"id": "T-1", "pdf": "set.pdf", "sheets": [1, 2], "out": "out", "material_list": [
        {"line": 1, "item": "3/4 copper", "system": "Cold water", "size": "3/4", "unit": "ft", "qty": 120},
        {"line": 2, "item": "toilet", "unit": "ea", "qty": 2},
        {"line": 3, "item": "unlooked-at thing", "unit": "ea", "qty": 9}]}
    (tmp_path / "task.json").write_text(json.dumps(task))
    assert agent.start(tmp_path / "task.json")["status"] == "needs_review"
    return tmp_path


@pytest.fixture
def job(started, tmp_path, capsys):
    shutil.copytree(started, tmp_path, dirs_exist_ok=True)
    task = json.loads((tmp_path / "task.json").read_text())

    def finish(**f):
        (tmp_path / "f.json").write_text(json.dumps(f))
        code, said = go(capsys, "finish", tmp_path / "out", tmp_path / "f.json")
        return said["error"] if code else json.loads((tmp_path / "out/result.json").read_text())
    return tmp_path, task, finish, capsys


def test_whole_job(job):
    tmp, task, finish, capsys = job
    first = json.loads((tmp / "out/result.json").read_text())
    assert [c["result"] for c in first["compared"]] == ["over", "not checked", "not checked"]      # never "match" for what nobody looked at
    loose = [u["run"] for u in first["unsized"]]
    assert len(loose) == 1 and not first["unsized"][0]["in_totals"]                         # the pipe nobody tagged is pointed out, not added in
    seen = {"sheet": 1, "box": [440, 1180, 900, 1210]}
    f = {"counts": [{"item": "toilet", "qty": 3, "basis": "seen", "line": 2, **seen}, {"item": "thing", "qty": 9, "basis": "seen", "line": 3, **seen}],
         "sizes": [{"runs": loose, "size": '2"', "system": "Sanitary waste", "basis": "isometric", "sheet": 2, "box": [1690, 690, 1710, 900]}],
         "verticals": [{"what": "drop", "system": "Cold water", "size": "3/4", "from": 10, "to": 2, "source": "P-101"},
                       {"what": "riser", "system": "Vent", "size": "2", "from": 0, "to": None, "source": "not on the prints"}]}
    r = finish(**f)
    bare = finish(**{**f, "sizes": [{**f["sizes"][0], "size": None}]})
    q = next(q["id"] for q in bare["questions"] if q["question"].startswith("Some pipe has no size"))
    assert "closes by itself" in finish(**{**f, "sizes": [{**f["sizes"][0], "size": None}], "settled": {q: "fine"}})        # cannot be waved through
    f["settled"] = {q["id"]: "checked on the plan" for q in r["questions"] if q["for"] == "agent"}
    r = finish(**f)
    assert r["status"] == "needs_answers"
    c = {x["line"]: x for x in r["compared"]}
    assert (c["2"]["result"], c["2"]["difference"], c["3"]["result"]) == ("short", -1, "match")
    assert abs(c["1"]["prints"] - 108) < 1                                                # 100 ft on plan and an 8 ft drop
    assert not r["unsized"] and next(p for p in r["pipe"] if p["system"] == "Sanitary waste" and p["size"] == "2")["feet"] == 20
    waiting = finish(**{**f, "counts": f["counts"][:1], "cannot_check": [{"lines": [3], "why": "never drawn"}],
                        "verticals": [{**f["verticals"][0], "to": None}], "settled": {**f["settled"]}})
    c = {x["line"]: x for x in waiting["compared"]}
    assert waiting["status"] == "needs_answers" and (c["1"]["result"], c["3"]["result"]) == ("waiting", "cannot check")
    assert abs(c["1"]["prints"] - 100) < 1
    # the height arrives, so nothing is open
    f["verticals"][1]["to"] = 12
    r = finish(**f)
    assert r["status"] == "complete"
    assert next(p for p in r["pipe"] if p["system"] == "Vent")["vertical_feet"] == 12


def test_traces_are_measured_here_and_never_on_isometrics(job):
    tmp, task, finish, _ = job
    data = json.loads((tmp / "out/data.json").read_text())
    main = [r["id"] for r in data["sheets"][0]["runs"] if r["size"] == "3/4"]                # two runs, split at the tee
    path = [[400, 500], [400 + 100 * FT, 500]]
    t = {"path": path, "system": "Cold water", "size": "1", "basis": "tag", "sheet": 1, "box": [400, 480, 1300, 510]}
    assert "twice" in finish(traces=[t])
    r = finish(traces=[{**t, "replaces": main}])
    assert abs(next(p for p in r["pipe"] if p["size"] == "1")["feet"] - 100) < .5
    assert "cover only" in finish(traces=[{**t, "path": [path[0], [400 + 30 * FT, 500]], "replaces": main[:1]}])
    assert "the same Cold water pipe" in finish(traces=[{**t, "replaces": main}, {**t, "replaces": main}])
    under = finish(traces=[{**t, "system": "Hot water"}])                                    # hot right under cold is two pipes
    assert abs(next(p for p in under["pipe"] if p["system"] == "Hot water")["feet"] - 100) < .5
    assert finish(traces=[{**t, "stacked": "branch under its main, see the isometric"}])["pipe"]
    assert "cannot be measured" in finish(traces=[{**t, "sheet": 2}])


@pytest.mark.parametrize("bad, says", [
    ({"counts": [{"item": "valve", "qty": 2, "basis": "seen"}]}, "is not in this PDF"),
    ({"counts": [{"item": "valve", "qty": 2, "basis": "seen", "sheet": 1}]}, "box"),
    ({"counts": [{"item": "valve", "qty": 2, "basis": "assumed", "sheet": 1, "box": [1, 1, 9, 9]}]}, "why"),
    ({"counts": [{"item": "valve", "qty": 2, "basis": "seen", "sheet": 1, "box": [1, 1, 9, 9], "line": 77}]}, "no line 77"),
    ({"verticals": [{"what": "drop", "from": 9, "to": 1}]}, "source"),
    ({"settled": {"Qnope": "fine"}}, "no question"),
    ({"feet": 100}, "does not know")])
def test_unproven_findings_are_refused(job, bad, says):
    assert says in job[2](**bad)


def test_answers_come_back_in_the_task(job):
    tmp, task, finish, capsys = job
    q = finish(ask=[{"question": "Which main?", "why": "Two are drawn"}])["questions"][-1]
    asked = next(x for x in json.loads((tmp / "out/result.json").read_text())["questions"] if x["question"] == "Which main?")
    task["answers"] = {asked["id"]: "The north one"}
    (tmp / "task.json").write_text(json.dumps(task))
    assert go(capsys, "start", tmp / "task.json")[0] == 0
    again = next(x for x in finish(ask=[{"question": "Which main?"}])["questions"] if x["id"] == asked["id"])
    assert (again["for"], again["answer"]) == ("answered", "The north one")


def test_a_counting_task_can_be_finished(job):
    tmp, task, finish, _ = job
    t = json.loads((tmp / "out/task.json").read_text())
    t.update(only="counts", material_list=[m for m in t["material_list"] if m["line"] == "2"])
    (tmp / "out/task.json").write_text(json.dumps(t))
    here = {"item": "toilet", "line": 2, "sheet": 1, "box": [440, 1180, 900, 1210]}
    assert finish()["status"] == "needs_review"                                                  # not until its line is counted
    r = finish(counts=[{**here, "qty": 2, "basis": "seen"}, {**here, "qty": 1, "basis": "assumed", "why": "half hidden"}])
    assert r["status"] == "complete" and (r["compared"][0]["prints"], r["compared"][0]["assumed"]) == (3, 1)


def test_look_and_bad_tasks(job):
    tmp, _, _, capsys = job
    code, said = go(capsys, "look", tmp / "out", 1, 440, 1180, 900, 1210)
    pix = pymupdf.Pixmap(said["picture"])
    assert said["sheet_size"] == [2592, 1728]
    assert go(capsys, "look", tmp / "out", 1, 2000, 1500, 9999, 9999)[1]["box"] == [2000, 1500, 2592, 1728]
    assert code == 0 and max(pix.width, pix.height) <= 1568
    for t, says in (({"id": "x"}, "pdf"), ({"id": "x", "pdf": "none.pdf"}, "No such file"), ({"id": "x", "pdf": "a", "colour": 1}, "does not know"),
                    ({"id": "x", "pdf": "job.pdf", "sheets": ["P-999"]}, "P-999")):
        (tmp / "t.json").write_text(json.dumps(t))
        code, said = go(capsys, "start", tmp / "t.json")
        assert code == 1 and says in said["error"]


def test_a_sheet_not_read_can_be_cited_but_not_measured(job):
    tmp, _, finish, capsys = job
    d = json.loads((tmp / "out/data.json").read_text())
    d["other_sheets"] = [{**d["sheets"].pop(), "number": "P-501", "detail": False}]
    (tmp / "out/data.json").write_text(json.dumps(d))
    here = {"sheet": "P-501", "box": [10, 10, 90, 90]}
    assert go(capsys, "look", tmp / "out", "P-501", 10, 10, 90, 90)[0] == 0
    assert finish(counts=[{"item": "valve", "qty": 1, "basis": "note", **here}])["counts"][0]["sheet"] == "P-501"
    assert "not read in detail" in finish(traces=[{"path": [[10, 10], [90, 10]], "size": "1", "system": "Vent", "basis": "tag", **here}])


def test_an_answered_height_still_has_to_be_used(job):
    tmp, task, finish, capsys = job
    drop = {"what": "drop", "system": "Vent", "size": "2", "from": 9, "to": None, "source": "asked"}
    q = next(q for q in finish(verticals=[drop])["questions"] if q["question"].startswith("Heights"))
    assert q["for"] == "coordinator" and q["why"] == "drop"
    saved = json.loads((tmp / "out/task.json").read_text())
    saved["answers"] = {q["id"]: "It is 1 ft"}
    (tmp / "out/task.json").write_text(json.dumps(saved))
    again = {x["id"]: x for x in finish(verticals=[drop])["questions"]}
    assert again[q["id"]]["for"] == "agent"
    assert q["id"] not in {x["id"] for x in finish(verticals=[{**drop, "to": 1}])["questions"]}
