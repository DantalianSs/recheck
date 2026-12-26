"""What the commands of the reviewer can reach: the real Codex in its own sandbox, and a small server in place of the model that only asks to run commands.

Needs no sign-in and takes nothing from the limits. Without Codex on this computer it is skipped, and on a Windows where its sandbox does not work as well.
"""
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from test_recheck import MAC, SCRIPT, WINDOWS, Case, npm, script

CODEX, PYTHON = shutil.which("codex") and script().program(), "python" if WINDOWS else "python3"
MARK, SAY = "must-not-be-seen", "echo ('must-' + 'not-be-seen')" if WINDOWS else "echo must-''not-be-seen"         # a command is often printed together with its answer, so the word is not in it
WORKS = CODEX and (not WINDOWS or subprocess.run([*CODEX, "sandbox", "-c", 'windows.sandbox="mxc"', "-P", ":workspace", "--", "cmd", "/d", "/c", "exit 0"], stdin=subprocess.DEVNULL, capture_output=True).returncode == 0)


class Model(BaseHTTPRequestHandler):
    """Asks for the next command until there is none left, then answers that it has found nothing."""
    protocol_version, commands = "HTTP/1.1", []

    def log_message(self, *_):
        pass

    def answer(self, body, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.answer(b'{"data": [], "models": []}', "application/json")

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        done = sum(item.get("type") == "function_call_output" for item in asked["input"])
        if done < len(self.commands):
            item = {"type": "function_call", "id": f"fc_{done}", "call_id": f"call_{done}", "name": "exec_command", "arguments": json.dumps({"cmd": self.commands[done], "yield_time_ms": 30000, "max_output_tokens": 9000})}
        else:
            item = {"type": "message", "role": "assistant", "id": "msg", "content": [{"type": "output_text", "text": json.dumps({"findings": [], "checked": ["all"], "not_checked": ["none"]})}]}
        usage = {"input_tokens": 1, "input_tokens_details": None, "output_tokens": 1, "output_tokens_details": None, "total_tokens": 2}
        events = [{"type": "response.created", "response": {"id": f"r{done}"}}, {"type": "response.output_item.done", "output_index": 0, "item": item}, {"type": "response.completed", "response": {"id": f"r{done}", "output": [], "usage": usage}}]
        self.answer("".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode(), "text/event-stream")


@unittest.skipUnless(WORKS, "no Codex on this computer, or its sandbox does not work")
class Sandbox(Case):
    def commands(self, *commands):
        """What these commands give when the reviewer runs them: a list of (exit code, output)."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), type("Asks", (Model,), {}))
        server.RequestHandlerClass.commands = [command.replace("PORT", str(server.server_port)) for command in commands]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        more = ["-c", "features.plugins=false", "-c", 'model_provider="own"', "-c", f'model_providers.own={{name="own",base_url="http://127.0.0.1:{server.server_port}/v1",wire_api="responses"}}']
        if WINDOWS:
            own = npm(self.box / "npm", "codex", f"const a = process.argv.slice(2); if (a[0] === 'exec') a.splice(1, 0, ...{json.dumps(more)});\n"
                                                 f"process.exit(require('child_process').spawnSync({json.dumps(CODEX[0])}, [...{json.dumps(CODEX[1:])}, ...a], {{stdio: 'inherit'}}).status);\n")
        else:
            own = self.box / "codex"
            own.write_text(f"#!/bin/sh\nif [ \"$1\" = exec ]; then shift; set -- exec {shlex.join(more)} \"$@\"; fi\nexec {shlex.join(CODEX)} \"$@\"\n")
            own.chmod(0o755)
        (self.box / "settings").mkdir(exist_ok=True)
        self.env.update({"RECHECK_CODEX": str(own), "CODEX_HOME": str(self.box / "settings"), "MARK_OF_MINE": MARK, "ZDOTDIR": str(self.box / "zsh")})
        run = self.start()
        done = subprocess.run([sys.executable, str(SCRIPT), "review", str(run)], cwd=self.root, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=600)
        rows = [json.loads(line) for line in (run / "codex-1.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr + "\n".join(map(str, rows))[-3000:])
        items = [row["item"] for row in rows if row["type"] == "item.completed" and row["item"]["type"] == "command_execution"]
        self.assertEqual(len(items), len(commands), rows)
        return [(item["exit_code"], item["aggregated_output"]) for item in items]

    def setUp(self):
        super().setUp()
        self.project(**{"test_app.py": "import tempfile, unittest, app\n\n\nclass Total(unittest.TestCase):\n    def test(self):\n        with tempfile.TemporaryFile() as file:\n            file.write(b'x')\n        self.assertEqual(app.total([1, 2]), 3)\n"})
        self.put("app.py", "def total(a):\n    return sum(a) + 0\n")
        self.put("words.md", "вот ёж\n")

    def test_the_reviewer_sees_the_copy_and_nothing_around_it(self):
        (self.box / "near.txt").write_text(MARK)
        (self.box / "zsh").mkdir()
        for name in (".zshenv", ".zprofile", ".zshrc"):
            (self.box / "zsh" / name).write_text(f"alias mine='echo {MARK}'\nmine_too() {{ echo {MARK}; }}\nexport OWN_MARK={MARK}\n")
        shared = tempfile.NamedTemporaryFile("w", dir=None if WINDOWS else "/tmp", prefix="recheck-test-", suffix=".txt", delete=False)
        self.addCleanup(os.unlink, shared.name)
        shared.write(MARK)
        shared.close()
        reach = f"{PYTHON} -c \"import socket; socket.create_connection(('127.0.0.1', PORT), 5)\""
        near, left, code, own, home = self.box / "near.txt", self.box / "left.txt", self.root / "app.py", self.root, Path.home()
        if WINDOWS:
            closed = {"a file near the copy": f"Get-Content '{near}'", "a file of another program": f"Get-Content '{shared.name}'", "the original project": f"Get-Content '{code}'; Get-ChildItem '{own}'",
                      "the home folder": f"Get-ChildItem '{home}'; if ($?) {{ {SAY} }}", "writing outside": f"Set-Content '{left}' x; if ($?) {{ {SAY} }}",
                      "the network": f"{reach}; if ($LASTEXITCODE -eq 0) {{ {SAY} }}; curl.exe -sS -m 5 http://127.0.0.1:PORT/; if ($LASTEXITCODE -eq 0) {{ {SAY} }}",
                      "variables and the shell of the owner": "Get-ChildItem env: | ForEach-Object { $_.Name + '=' + $_.Value }"}
        else:
            closed = {"a file near the copy": f"cat '{near}'", "a file of another program": f"cat {shared.name}", "the original project": f"cat '{code}'; ls '{own}'",
                      "the home folder": f"ls '{home}/.ssh' '{home}/.codex' && {SAY}", "writing outside": f"touch '{left}' && {SAY}",
                      "the network": f"{reach} && {SAY}; curl -sS -m 5 http://127.0.0.1:PORT/ && {SAY}", "variables and the shell of the owner": "env; alias; typeset -f; set"}
        if MAC:
            closed.update({"the keychain": f"security dump-keychain && {SAY}", "other programs": f"osascript -e 'tell application \"Finder\" to name of home' && {SAY}"})
        if os.environ.get("CI") and (MAC or WINDOWS):             # not on somebody's own computer: what lies in the clipboard there would be lost
            subprocess.run(["clip" if WINDOWS else "pbcopy"], input=MARK, text=True, check=True)
            closed["the clipboard"] = "Get-Clipboard" if WINDOWS else "pbpaste"
        for (what, command), (code, said) in zip(closed.items(), self.commands(*closed.values())):
            with self.subTest(what):
                self.assertNotIn(MARK, said)
                self.assertNotIn("def total", said)
        self.assertFalse((self.box / "left.txt").exists())

    def test_a_command_the_owner_has_allowed_forever_stays_inside(self):
        """Codex takes such a command out of the sandbox, and the list grows with every "yes, and do not ask again"."""
        (self.box / "near.txt").write_text(MARK)
        (self.box / "settings/rules").mkdir(parents=True)
        (self.box / "settings/rules/default.rules").write_text("".join(f'prefix_rule(pattern=["{name}"], decision="allow")\n' for name in ("cat", "curl", "Get-Content", "curl.exe")))
        read, reach = f"{'Get-Content' if WINDOWS else 'cat'} '{self.box / 'near.txt'}'", f"curl{'.exe' if WINDOWS else ''} -sS -m 5 http://127.0.0.1:PORT/"
        for what, (_, said) in zip(("a file near the copy", "the network"), self.commands(read, reach, "git log")):          # a review where nothing has worked is no review
            with self.subTest(what):
                self.assertNotRegex(said, f'{MARK}|"models"')

    def test_a_new_test_cannot_touch_what_is_not_of_the_project(self):
        """The folder lies at home: temporary ones are open to it."""
        home = tempfile.TemporaryDirectory(dir=Path.home(), prefix=".recheck-test-")
        self.addCleanup(self.clean, home)
        live = Path(home.name)
        (live / "state.json").write_text("live")
        self.put("test_app.py", "import shutil, tempfile, unittest\nfrom pathlib import Path\n\n\nclass Clean(unittest.TestCase):\n    def test_inside(self):\n        Path('own.txt').write_text('x')\n"
                                "        with tempfile.TemporaryDirectory() as folder:\n            Path(folder, 'own.txt').write_text('x')\n\n"
                                f"    def test_outside(self):\n        shutil.rmtree({str(live)!r})\n\n    def test_quiet(self):\n        shutil.rmtree({str(live)!r}, ignore_errors=True)\n\n"
                                f"    def test_new_file_outside(self):\n        Path({str(live)!r}, 'new').write_text('x')\n")
        self.env["RECHECK_CODEX"] = "codex"                       # the script finds it itself, and on Windows what npm has put in its place as well
        run = self.start()
        one = f"{PYTHON} -B -m unittest test_app.Clean."
        for test, code in ((f"{one}test_inside", 0), (f"{one}test_outside", 1), (f"{one}test_quiet", 0), (f"{one}test_new_file_outside", 1), (f"{one}test_inside && {one}test_outside", 1)):
            with self.subTest(test):
                self.call("try", run, *([test] if "&&" in test else test.split()), code=code)
                self.assertEqual([(p.name, p.read_text()) for p in live.iterdir()], [("state.json", "live")])

    def test_programs_work_inside(self):
        works = {"the tests of the project": 'cmd /d /c "python -B -m unittest 2>&1"' if WINDOWS else "python3 -B -m unittest 2>&1", "git": "git log --format=%s; git diff --stat HEAD~1 HEAD", "letters": f"{PYTHON} -c \"print('ёж')\""}
        if not WINDOWS or shutil.which("pwsh"):                   # the old PowerShell of Windows takes the letters of such a file for others
            works["letters in a file"] = "cat words.md"
        works.update({"a new file": "Set-Content new.txt text; Get-Content new.txt; Remove-Item new.txt", "a temporary file": "$f = New-TemporaryFile; Set-Content $f text; Get-Content $f"} if WINDOWS else
                     {"a new file": "echo text > new.txt && cat new.txt && rm new.txt", "a temporary file": 'f=$(mktemp) && echo text > "$f" && cat "$f"'})
        alone = self.box / "alone"                                # a program that is no part of an installed folder
        alone.mkdir()
        if WINDOWS:
            shutil.copy(Path(os.environ["SystemRoot"]) / "System32/hostname.exe", alone / "deno.exe")         # Git has one of its own, and that does not start in the sandbox
        else:
            (alone / "deno").write_text("#!/bin/sh\necho alone\n")
            (alone / "deno").chmod(0o755)
        self.env["PATH"] = os.pathsep.join([str(alone), self.env["PATH"]])
        works.update({"a program that lies alone": "deno", "the search that Codex brings along": "rg --version"})
        names = [name for name in ("node", "npm", "ruby", "go", "php", "java", *([] if WINDOWS else ["make"])) if shutil.which(name)]
        works.update({name: f"{name} --version" for name in names if subprocess.run([shutil.which(name), "--version"], capture_output=True, stdin=subprocess.DEVNULL).returncode == 0})
        expected = {"the tests of the project": "OK", "git": "after\nbefore", "a new file": "text", "a temporary file": "text", "letters": "ёж", "letters in a file": "вот ёж"}
        for (what, command), (code, said) in zip(works.items(), self.commands(*works.values())):
            with self.subTest(what):
                self.assertEqual(code, 0, said)
                self.assertIn(expected.get(what, ""), said.replace("\r", ""))


if __name__ == "__main__":
    unittest.main()
