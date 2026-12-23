"""The command install.sh makes: it must take a PDF in without ever writing over one."""
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_taking_in_a_pdf(tmp_path):
    body = re.search(r"cat <<'END'\n(.*?)\nEND\n", (ROOT / "install.sh").read_text(), re.S)[1]
    jobs = tmp_path / "my jobs"
    jobs.mkdir()
    cmd = tmp_path / "connector"
    cmd.write_text(f"#!/usr/bin/env bash\njobs='{jobs}'\n{body}\n")

    def take(name, data):
        (tmp_path / f".takeoff-incoming-{name}").write_bytes(data)
        r = subprocess.run(["bash", cmd, "--take", name], env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, text=True)
        return r.returncode, r.stdout.strip()

    assert take("a.pdf", b"%PDF-1 one") == (0, "a.pdf")
    assert take("a.pdf", b"%PDF-1 two") == (0, "a-2.pdf")
    assert take("a.pdf", b"%PDF-1 one") == (0, "a.pdf")                      # the same print again
    assert take("b.pdf", b"hello")[0] == 1 and take("c;d.pdf", b"%PDF-1")[0] == 1
    assert {p.name: p.read_bytes() for p in jobs.iterdir()} == {"a.pdf": b"%PDF-1 one", "a-2.pdf": b"%PDF-1 two"}
    assert not list(tmp_path.glob(".takeoff-incoming-[ab]*"))
