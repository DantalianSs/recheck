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
else:
    arguments = sys.argv[1:]
    place = Path(arguments[arguments.index("-C") + 1])
    git = lambda *a: subprocess.run(["git", *a], cwd=place, capture_output=True, text=True, errors="surrogateescape").stdout
    seen = {"arguments": arguments, "task": sys.stdin.read(), "diff": git("diff", "HEAD~1", "HEAD"), "commits": git("log", "--all", "--format=%s").split(), "objects": git("rev-list", "--all", "--objects"),
            "files": sorted(str(p.relative_to(place)) for p in place.rglob("*") if p.is_file() and ".git/" not in str(p))}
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
