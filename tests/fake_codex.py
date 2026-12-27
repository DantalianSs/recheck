#!/usr/bin/env python3
"""Stands in for Codex in the tests: tells its limits and answers a review with what the test has put into FAKE_DIR."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

box = Path(os.environ["FAKE_DIR"])
plan = json.loads((box / "plan.json").read_text())
if sys.argv[1] == "app-server":
    for _ in range(3):
        sys.stdin.readline()
    if plan.get("five") is None:
        sys.exit(1)
    answer = {"rateLimits": {"primary": {"usedPercent": plan["five"], "resetsAt": plan.get("reset", time.time() + 60)}, "secondary": {"usedPercent": plan["week"], "resetsAt": time.time() + 9999}},
              "rateLimitResetCredits": {"availableCount": plan.get("resets", 0)}}
    if plan["five"] >= 100 and plan.get("reset", 0) > time.time():
        pass                                                      # still used up
    elif plan["five"] >= 100 and "reset" in plan:
        answer["rateLimits"]["primary"]["usedPercent"] = 0
    # Both answers in one piece, the way the real one sometimes sends them.
    os.write(1, (json.dumps({"id": 1, "result": {}}) + "\n" + json.dumps({"id": 2, "result": answer}) + "\n").encode())
    time.sleep(30)
elif sys.argv[1:4] == ["sandbox", "-P", ":workspace"]:             # a new test runs in it for the first time
    sys.exit(subprocess.run(sys.argv[sys.argv.index("--") + 1:], cwd=sys.argv[sys.argv.index("-C") + 1]).returncode)
elif sys.argv[1] == "sandbox" and ["-P", "box"] in (sys.argv[4:6], sys.argv[6:8]):          # the fence of the helpers: the script tries whether it holds
    kind, script = plan.get("fence", "holds"), sys.argv[-1]
    for hole, open_, shut in (("writes", "echo out > ", "false "), ("doors", "ls ", "false "), ("sockets", ".connect(", ".closed(")):          # one that is no sandbox at all lets one of them through
        if kind != hole:
            script = script.replace(open_, shut)
    sys.exit("no permission" if kind == "broken" else subprocess.run(["bash", "-c", script], cwd=sys.argv[sys.argv.index("-C") + 1]).returncode)
elif sys.argv[1] == "sandbox":                                      # Windows looks through it before the code is shown
    file, place, said = Path(sys.argv[-1]), Path(sys.argv[sys.argv.index("-C") + 1]), plan.get("sandbox", "")
    if "git" in sys.argv:
        print(plan.get("git", "seen: after"))
    else:
        print(file.read_text() if place in file.parents and said in ("", "open") or said == "open" else said or "Access is denied.")
else:
    arguments = sys.argv[1:]
    place = Path(arguments[arguments.index("-C") + 1])
    git = lambda *a: subprocess.run(["git", *a], cwd=place, capture_output=True, text=True, encoding="utf-8", errors="surrogateescape").stdout
    seen = {"arguments": arguments, "pid": os.getpid(), "task": sys.stdin.buffer.read().decode("utf-8"), "diff": git("diff", "HEAD~1", "HEAD"), "commits": git("log", "--all", "--format=%s").split(), "objects": git("rev-list", "--all", "--objects"),
            "files": sorted(p.relative_to(place).as_posix() for p in place.rglob("*") if p.is_file() and ".git/" not in p.as_posix())}
    (box / f"seen-{len(list(box.glob('seen-*')))}.json").write_text(json.dumps(seen))
    if plan.get("touch"):
        (place / plan["touch"]).write_text("changed by the reviewer")
    time.sleep(plan.get("sleep", 0))
    for _ in range(plan.get("commands", 3)):
        print(json.dumps({"type": "item.completed", "item": {"type": "command_execution", "exit_code": plan.get("exit", 0), "aggregated_output": plan.get("output", "")}}))
    if plan.get("error"):
        print(json.dumps({"type": "turn.failed", "error": {"message": plan["error"]}}))
        sys.exit(1)
    Path(arguments[arguments.index("-o") + 1]).write_text(json.dumps({"findings": plan.get("findings", []), "checked": ["всё"], "not_checked": []}))
