# Print reader

Turns a PDF set of prints into something Claude (or you) can do a takeoff from. PDF only. No CAD or Revit files needed.
Your PDF is never changed; everything is written to a new folder.

## Run it

In a Claude Code session on this repo, attach the PDF and say "run the print reader on this". Or by hand:

    cd print-reader
    sudo apt-get install tesseract-ocr      # reads lettering that is only a picture
    pip install -r requirements.txt
    python3 -m print_reader "Job Plans.pdf"

By default it reads the P sheets in detail. `--sheets P-101,P-102` picks sheets, `--all` reads every sheet, `-o FOLDER` sets the output folder.

## What you get

| File | What it is |
|---|---|
| `START_HERE.md` | Short summary and the list of questions. Give this to Claude first. |
| `takeoff.xlsx` | Pipe by system and size, counts, up/down callouts, schedules, questions |
| `marked-up.pdf` | A copy of the prints with everything it counted highlighted, one layer per system. **Dashed means no size was found.** |
| `tiles/` | Zoomed-in pictures of each sheet, small enough for Claude to read clearly |
| `settings.json` | Where you put corrections |

## What to trust

- **Check `marked-up.pdf` before using any number.** If pipe is not highlighted, it is not in the footage.
- Sizes come only from a tag or leader on the pipe. Anything unclear says "not labeled". It never guesses, so expect a lot of these.
- Lengths are flat pipe on plans only. No risers, drops, fittings or waste.
- "Checks out" beside a scale means written dimensions, or the drawn width of the pipe, agree with it. Otherwise check one known distance yourself.
- Isometrics, risers and details are not measured. Enlarged plans are, and usually repeat pipe that is on the main plan. Count it once.
- Counts are tags, not fixtures. Some sets put two tags on one fixture. Do not add those together.
- **Scans are weak.** On a busy scanned sheet it misses most sizes and can get some wrong. Scan footage is listed separately. Ask for the PDF made straight from the design software.
- **Colored 3D-model prints** (pipe shown as solid green or purple bands) are traced from the picture. "Drawn like 2"" means the pipe has the same
  drawn width as pipe tagged 2" on that sheet. It is a hint, not a tag. Where hot sits right under cold, the plan shows one line and so does the reader.
- An overall site plan, a floor plan and its match-line neighbor can show the same pipe. Feet are listed by sheet so you can count it once.
- If the prints write a length ("APPROX. 880 LF"), it is in the questions. Check the measured feet against it.
- Compared with one finished takeoff so far, a small job. Long mains were close. Small copper sizes were mostly not read. Do not price from it alone.

## Fixing what it got wrong

Edit `settings.json` in the output folder, then run again with `--settings that-folder/settings.json`.

| Setting | Example | Use |
|---|---|---|
| `scales` | `{"P-101": "1/8\" = 1'-0\""}` | Scale missing or wrong |
| `pipe_lines` / `ignore_lines` | names from the Linework tab | It missed a pipe line type, or took something else for pipe |
| `line_systems` | `{"no layer \| 1.2 pt \| #00ff00": "Sanitary waste"}` | Line type or color shows the system |
| `systems` | `{"Medical air": ["MA"]}` | Abbreviations it does not know |
| `symbols` | `{"floor drain": {"tile": "P-101_r1c2.png", "box": [410, 220, 470, 280]}}` | Count every copy of a symbol. `box` is left, top, right, bottom in pixels on that tile |
| `verticals` | `[{"what": "drop to HB-1", "system": "Cold water", "size": "3/4", "from": 52, "to": 44, "source": "P-1.0, schedule"}]` | Drops and risers. Heights in feet, all from the same zero. Leave a height `null` if you do not have it and it stays "height needed" |

Isometrics are never measured. They are not to scale. Use them for sizes and what connects to what, and enter real heights here.

## Giving it to another AI

`python3 -m print_reader.agent` takes a task file and returns one checked `result.json`. Point the AI at [AGENT.md](AGENT.md); it needs nothing else.

## Connecting a Claude agent

`connector.py` gives a Claude agent the print reader as tools (it is an MCP server). The agent needs no shell and no file access.
It can only use PDFs in the folder you name, and puts its results in a `takeoffs` folder there. It runs on the same computer as the agent.
The PDFs stay on that computer, but the pictures and text the agent looks at go to Claude, as with anything you show it.

On Linux:

    ./install.sh ~/takeoff-jobs

It installs into its own `.venv` folder, makes the jobs folder, checks that everything works, and prints the line that connects Claude Code. Run that line once.

For anything else, use the full paths it prints: its `.venv/bin/python` where it says `python3` below.

**Claude desktop app**: Settings, Developer, Edit Config, then restart the app

```json
{"mcpServers": {"print-reader": {"command": "python3", "args": ["/path/to/print-reader/connector.py", "--jobs", "/path/to/jobs"]}}}
```

**Your own agent (Claude Agent SDK, Python)**

```python
from claude_agent_sdk import ClaudeAgentOptions, query

options = ClaudeAgentOptions(
    mcp_servers={"print-reader": {"command": "python3", "args": ["/path/to/print-reader/connector.py", "--jobs", "/path/to/jobs"]}},
    tools=[],                                   # no shell, no files: only the print reader
    allowed_tools=["mcp__print-reader"],
)
# async for message in query(prompt="Job id job-12, plans.pdf. Count the ball valves on P-501 ...", options=options): ...
```

Then give the agent the coordinator's task in plain words: a job id, the PDF, what to take off, and the material list if there is one.

**Claude app on Windows, print reader on the Linux computer**

Both computers must be on the same network or VPN. Nothing is put on the internet.

1. On the Linux computer, run `./install.sh`, then `sudo apt-get install -y openssh-server` so it accepts logins.
2. Copy `windows-setup.ps1` to the Windows computer. In PowerShell, in the folder it is in:

       powershell -ExecutionPolicy Bypass -File .\windows-setup.ps1 -Linux name@address

   `install.sh` prints the name and address. It asks for the Linux password once, then makes a key so it is not needed again.
3. Close the Claude app completely, from the system tray too, and open it again.

To send prints: right-click the PDFs, **Send to**, **Takeoff**. (On Windows 11, **Show more options** first.) Then tell Claude the file name and what to take off.
Attaching a PDF to a Claude chat does not send it to the print reader. A print with a name that is already there is saved under a new name, never over the old one.

An agent that runs on Claude's servers (claude.ai or Managed Agents) cannot start a program on your computer. It would need this hosted at a web address with a login, which is not built.

## Tests

    python3 -m pytest tests

These draw small prints with known lengths, sizes and counts, then check the reader gets them right: linework, sideways sheets, crooked scans and wrong scales, and pipe drawn as a colored model picture.
