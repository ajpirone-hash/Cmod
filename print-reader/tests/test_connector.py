"""The connector, used the way Claude uses it: a real MCP client over stdin/stdout."""
import asyncio
import base64
import json
import sys
from pathlib import Path

import pymupdf
from make_print import plan
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = Path(__file__).parents[1] / "connector.py"


def test_a_job_through_the_connector(tmp_path):
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    plan(jobs / "job.pdf")
    plan(tmp_path / "private.pdf")
    (jobs / "link.pdf").symlink_to(tmp_path / "private.pdf")

    async def go():
        # started from another folder, as a desktop app would
        async with stdio_client(StdioServerParameters(command=sys.executable, args=[str(SERVER), "--jobs", str(jobs)], cwd=str(tmp_path))) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()

                async def call(name, ok=True, **a):
                    x = await s.call_tool(name, a)
                    assert bool(x.is_error) != ok, x.content
                    return x.content

                async def data(name, **a):
                    return json.loads((await call(name, **a))[0].text)

                assert {t.name for t in (await s.list_tools()).tools} == {"how_to_do_a_takeoff", "list_jobs", "start_takeoff", "takeoff_status", "look",
                                                                          "finish_takeoff", "read_result"}
                how = (await call("how_to_do_a_takeoff"))[0].text
                assert "Never measure an isometric" in how and "`line_systems`" in how
                assert "job.pdf" in (await data("list_jobs"))["pdfs"]
                for bad in ("../private.pdf", str(tmp_path / "private.pdf"), "link.pdf", "nope.pdf"):
                    assert "no PDF called" in (await call("start_takeoff", False, id="a", pdf=bad))[0].text
                for bad in ("../a", "", "a/b", "."):
                    assert "job id" in (await call("start_takeoff", False, id=bad, pdf="job.pdf"))[0].text
                assert "file name" in (await call("start_takeoff", False, id="a", pdf="job.pdf", settings={"symbols": {"x": {"tile": "../../p.png"}}}))[0].text

                said = await data("start_takeoff", id="job-1", pdf="job.pdf", material_list=[{"line": 1, "item": "toilet", "unit": "ea", "qty": 2}])
                while said["status"] == "reading":
                    said = await data("takeoff_status", id="job-1")
                assert said["status"] == "needs_review"
                sheet = (await data("read_result", id="job-1", part="sheets"))["rows"][0]
                assert sheet["sheet"] == "P-101" and sheet["size_points"] == [2592, 1728]

                text, pic = await call("look", id="job-1", sheet="P-101", left=440, top=1180, right=900, bottom=1210)
                assert json.loads(text.text)["sheet"] == "P-101" and pymupdf.Pixmap(base64.b64decode(pic.data)).width > 1000
                await call("look", False, id="job-1", sheet="--help", left=1, top=1, right=9, bottom=9)

                count = {"item": "toilet", "qty": 3, "basis": "seen", "line": 1}
                assert "sheet" in (await call("finish_takeoff", False, id="job-1", findings={"counts": [count]}))[0].text.lower()
                good = {"counts": [{**count, "sheet": "P-101", "box": [440, 1180, 900, 1210]}]}
                said = await data("finish_takeoff", id="job-1", findings=good)
                assert (said["compared"][0]["result"], said["compared"][0]["difference"]) == ("short", -1)
                assert (await data("read_result", id="job-1", part="findings"))["findings"] == good

                (jobs / "junk.pdf").write_bytes(b"not a pdf")
                assert "Cannot open" in (await call("start_takeoff", False, id="junk", pdf="junk.pdf"))[0].text
                assert (await data("list_jobs"))["takeoffs"] == {"job-1": "needs_review", "junk": "no result, start again"}
    asyncio.run(asyncio.wait_for(go(), 100))
