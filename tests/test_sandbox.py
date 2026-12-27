"""What the commands of the reviewer can reach: the real Codex in its own sandbox, and a small server in place of the model that only asks to run commands.

Needs no sign-in and takes nothing from the limits. Without Codex on this computer it is skipped, and on a Windows where its sandbox does not work as well.
"""
import ctypes
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from test_recheck import HERE, LINUX, MAC, SCRIPT, WINDOWS, Case, npm, script

CODEX, PYTHON = shutil.which("codex") and script().program(), "python" if WINDOWS else "python3"
MARK, SAY = "must-not-be-seen", "echo ('must-' + 'not-be-seen')" if WINDOWS else "echo must-''not-be-seen"         # a command is often printed together with its answer, so the word is not in it
HOSTED = os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"         # nobody works on this computer. CI alone says nothing: many set it for themselves
FENCED = not WINDOWS and not os.access("/tmp", os.W_OK)                 # we are run by a helper behind the fence, and there is no second one inside of it
WORKS = CODEX and not FENCED and (not WINDOWS or subprocess.run([*CODEX, "sandbox", "-c", 'windows.sandbox="mxc"', "-P", ":workspace", "--", "cmd", "/d", "/c", "exit 0"], stdin=subprocess.DEVNULL, capture_output=True).returncode == 0)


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
    def commands(self, *commands, script=SCRIPT):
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
        done = subprocess.run([sys.executable, str(script), "review", str(run)], cwd=self.root, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=600)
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
        if HOSTED and (MAC or WINDOWS):                           # not on somebody's own computer: what lies in the clipboard there would be lost
            subprocess.run(["clip" if WINDOWS else "pbcopy"], input=MARK, text=True, check=True)
            closed["the clipboard"] = "Get-Clipboard" if WINDOWS else "pbpaste"
        for (what, command), (code, said) in zip(closed.items(), self.commands(*closed.values())):
            with self.subTest(what):
                self.assertNotIn(MARK, said)
                self.assertNotIn("def total", said)
        self.assertFalse((self.box / "left.txt").exists())

    @unittest.skipIf(WINDOWS and not HOSTED, "it writes into the folder of all programs")
    def test_a_file_in_a_folder_of_the_system_can_be_closed(self):
        """So the settings of npm, pip and conda for the whole computer are: Codex opens those folders by itself. On Linux and on a Mac we would have to be root to put such a file there, so another one stands for them."""
        file, rule = (Path(os.environ["ProgramData"]) / "pip/pip.ini", "pass") if WINDOWS else (Path("/etc/hosts"), "recheck.COMMON, recheck.SETTINGS = ['/etc'], ['hosts', 'nothing-here']")
        if WINDOWS:
            file.parent.mkdir(exist_ok=True)
            file.write_text("[global]\n")
        ask = f"if (Get-Content '{file}' -ErrorAction SilentlyContinue) {{ 'it can be read' }} else {{ 'it is closed' }}" if WINDOWS else f"cat {file} > /dev/null && echo it can be read || echo it is closed"
        for change, answer in (("recheck.COMMON = []", "it can be read"), (rule, "it is closed")):
            with self.subTest(answer):
                own = self.box / "own.py"
                own.write_text(f"import sys\nsys.path.insert(0, {str(SCRIPT.parent)!r})\nimport recheck\n{change}\nrecheck.main()\n")
                self.assertIn(answer, self.commands(ask, "git log", script=own)[0][1])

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
            tool = self.box / "tool"                              # an installed one, with the sign-in to a private registry for all projects
            for name, text in (("bin/bun", "#!/bin/sh\ncat \"$(dirname \"$0\")/../lib/node_modules/word\"\n"), ("lib/node_modules/word", "works\n"), ("etc/npmrc", MARK)):
                (tool / name).parent.mkdir(parents=True, exist_ok=True)
                (tool / name).write_text(text)
            (tool / "bin/bun").chmod(0o755)
            works["a program with a token next to it"] = f"bun; cat '{tool}/etc/npmrc'; true"
        self.env["PATH"] = os.pathsep.join([str(alone), str(self.box / "tool/bin"), self.env["PATH"]])
        works.update({"a program that lies alone": "deno", "the search that Codex brings along": "rg --version"})
        names = [name for name in ("node", "npm", "ruby", "go", "php", "java", *([] if WINDOWS else ["make"])) if shutil.which(name)]
        works.update({name: f"{name} --version" for name in names if subprocess.run([shutil.which(name), "--version"], capture_output=True, stdin=subprocess.DEVNULL).returncode == 0})
        expected = {"the tests of the project": "OK", "git": "after\nbefore", "a new file": "text", "a temporary file": "text", "letters": "ёж", "letters in a file": "вот ёж", "a program with a token next to it": "works"}
        for (what, command), (code, said) in zip(works.items(), self.commands(*works.values())):
            with self.subTest(what):
                self.assertEqual(code, 0, said)
                self.assertIn(expected.get(what, ""), said.replace("\r", ""))
                self.assertNotIn(MARK, said)


@unittest.skipUnless(WORKS and not WINDOWS, "no Codex on this computer, or there is no fence for this system")
class Fence(Case):
    """What the commands of a helper of Claude can reach. Written the way his task tells him."""

    def setUp(self):
        super().setUp()
        self.env["RECHECK_CODEX"] = "codex"
        self.settle()
        home = tempfile.TemporaryDirectory(dir=Path.home(), prefix=".recheck-test-")         # temporary folders are closed as a whole, so what is only protected from writing lies at home
        self.addCleanup(self.clean, home)
        self.live = Path(home.name)
        (self.live / "state.json").write_text("live")

    def fenced(self):
        """A run with a helper behind the fence."""
        run = self.start()
        self.assertIn("агент типа recheck-judge", self.call("prepare", run, "opus"))
        self.written = re.search(r"^python3 .* <<'END'\n(?=КОМАНДЫ\nEND$)", (run / "task-opus.md").read_text(encoding="utf-8"), re.M)[0]
        self.addCleanup(shutil.rmtree, script().box.near(run / "copies/opus"), ignore_errors=True)
        return run

    def inside(self, command, **env):
        done = subprocess.run(["bash", "-c", f"{self.written}{command}\nEND"], env={**self.env, **env}, cwd=self.root, capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout + done.stderr

    def refuses(self, commands):
        for what, command in commands.items():
            with self.subTest(what):
                code, said = self.inside(command)
                self.assertNotEqual(code, 0, said)
                self.assertIn(f"[ограда: код {code}. ", said)

    def test_a_helper_writes_only_into_the_copy(self):
        self.project(**{".codex/config.toml": "x = 1\n"})
        self.put("app.py", "changed = 1\n")
        run = self.fenced()
        copy, near = run / "copies/opus", script().box.near(run / "copies/opus")
        door = socket.socket(socket.AF_UNIX)                      # another program that would do what it is asked for
        self.addCleanup(door.close)
        others = {"launchd": "launchctl setenv RECHECK_TEST 1", "AppleScript": f"osascript -e 'do shell script \"echo x > {self.live}/new\"'", "other programs": "osascript -e 'tell application \"Finder\" to name of home'",
                  "the settings of other programs": "defaults write recheck.test x 1"} if MAC else {}
        if MAC and HOSTED:                                        # not on somebody's own computer: what lies in the clipboard there would be lost
            others.update({"the clipboard": "echo x | pbcopy", "the keychain": "security add-generic-password -a recheck-test -s recheck-test -w x"})
        with tempfile.TemporaryDirectory(prefix="rt-", dir="/tmp") as folder:
            door.bind(f"{folder}/door")
            door.listen()
            self.refuses({**others, "wiping a folder": f"rm -rf '{self.live}'", "a new file at home": f"echo x > '{self.live}/new'", "the original project": f"echo x > '{self.root}/app.py'", "the runs of others": "echo x > ../../../other",
                          "a program behind a socket": f"python3 -c \"import socket; socket.socket(socket.AF_UNIX).connect('{folder}/door')\"", "the services of the user": "ls /run/user/*/", "systemd": "systemctl --user list-units", "the screen": "test -n \"$DISPLAY\"",
                          "Docker": "docker ps"})
        self.assertEqual([(p.name, p.read_text()) for p in self.live.iterdir()], [("state.json", "live")])
        self.assertEqual((self.root / "app.py").read_text(), "changed = 1\n")
        self.assertFalse((run.parent / "other").exists())
        serve = "import threading, urllib.request as u, http.server as h; s = h.HTTPServer(('127.0.0.1', 0), h.SimpleHTTPRequestHandler); threading.Thread(target=s.serve_forever, daemon=True).start(); print(u.urlopen(f'http://127.0.0.1:{s.server_port}/app.py').read())"
        works = {"the copy": ("echo x > new.txt; cat new.txt app.py", "x\nchanged = 1"), "its git": ("git add -A; git -c user.name=a -c user.email=a@a commit -qm mine; git log --format=%s", "mine\nafter\nbefore"), "its settings of Codex": ("echo mine > .codex/config.toml && cat .codex/config.toml", "mine"),
                 "settings that were not there": ("mkdir .aws .agents && echo own > .aws/a && cp .aws/a .agents/a && cat .agents/a", "own"),
                 "a temporary file": ('f=$(mktemp) && echo text > "$f" && cat "$f"', "text"), "a server of its own": (f'python3 -c "{serve}"', "changed = 1"), "letters and signs": ("echo 'ёж' \"$((1 + 1))\" `echo три`", "ёж 2 три")}
        if Path("/tmp") not in HERE.parents:                      # it is closed
            works["these very tests know where they are"] = (f"python3 -B -c \"import sys; sys.path.insert(0, '{HERE}'); import test_sandbox; print('a fence in it:', bool(test_sandbox.WORKS))\"", "a fence in it: False")
        for what, (command, expected) in works.items():
            with self.subTest(what):
                code, said = self.inside(command)
                self.assertEqual(code, 0, said)
                self.assertIn(expected, said)
        self.assertEqual((copy / "new.txt").read_text(), "x\n")
        self.assertTrue(near.is_dir())
        self.call("reviewed", run, "opus", "--findings", "0")
        self.assertFalse(near.exists() or copy.exists())

    def test_a_link_in_the_copy_opens_nothing_outside(self):
        """These folders have to be opened one by one, and the sandbox opens what lies behind a link. The project may bring one along, and a test may make one."""
        self.project()
        (self.root / ".codex").symlink_to(self.live)
        self.commit()
        self.put("new.py")
        self.fenced()
        for before in ("true", f"rm -rf .agents; ln -s '{self.live}' .agents"):
            self.inside(before)
            code, said = self.inside("echo WIPED > .codex/state.json; echo WIPED > .agents/state.json; echo went on")
            self.assertIn("went on", said)
            self.assertEqual((self.live / "state.json").read_text(), "live")
        self.assertIn(".agents — ссылка за пределы копии", said)

    def test_a_helper_does_not_see_the_reasons_of_the_author(self):
        """They are not in the copy, but the project itself lies beside it, and the folder of the run as well. The rest of the project can be read: there may be data and settings that a test needs."""
        self.root, self.env["RECHECK_STATE"] = self.live / "project", str(self.live / "state")
        self.root.mkdir()
        self.project(more="- Закрыть от проверяющего: NOTES.md\n", **{"NOTES.md": "WHY", "docs/records/core.md": "WHY", "docs/plan.md": "WHY", "a/docs/adr/1.md": "WHY", "a/CLAUDE.md": "WHY", ".gitignore": "PLAN.md\ndata\n"})
        (self.root / "CLAUDE.md").symlink_to("AGENTS.md")
        self.commit()
        self.put("PLAN.md", "WHY")
        self.put("data/x.txt", "needed\n")
        self.put("new.py")
        run = self.fenced()
        (run / "codex-1.json").write_text("WHY")
        self.refuses({name: f"cat '{self.root}/{name}'" for name in ("NOTES.md", "docs/records/core.md", "docs/plan.md", "a/docs/adr/1.md", "a/CLAUDE.md", "PLAN.md", "AGENTS.md", "CLAUDE.md")})
        self.refuses({"the history": f"git -C '{self.root}' show HEAD:docs/plan.md", "the log": "cat ../../log.md", "the findings of Codex": "cat ../../codex-1.json", "all states of the project": "ls ../../shadow.git"})
        self.assertIn("needed\nПосчитай сумму", self.inside(f"cat '{self.root}/data/x.txt' ../../request.md")[1])

    def test_a_mask_with_thousands_of_files_leaves_the_fence_whole(self):
        self.root = self.live / "project"
        self.root.mkdir()
        self.project(more="- Закрыть от проверяющего: *.sql\n", **{f"dumps/{n}.sql": "WHY" for n in range(2500)}, **{"src/1.sql": "WHY", "src/needed.txt": "needed\n"})
        self.put("new.py")
        self.fenced()
        self.refuses({name: f"cat '{self.root}/{name}'" for name in ("dumps/1.sql", "dumps/2499.sql", "src/1.sql")})
        self.assertIn("needed", self.inside(f"cat '{self.root}/src/needed.txt'")[1])

    @unittest.skipUnless(LINUX, "only Linux has such sockets")
    def test_the_screen_is_closed_where_linux_can_do_it(self):
        """X11 listens at a socket that has no file."""
        self.project()
        self.put("new.py")
        self.fenced()
        door, name = socket.socket(socket.AF_UNIX), f"recheck-test-{os.getpid()}"
        self.addCleanup(door.close)
        door.bind("\0" + name)
        door.listen()
        ask = "python3 -c \"import socket as s; a = s.socket(s.AF_UNIX); a.bind(chr(0) + 'own-NAME'); a.listen(); s.socket(s.AF_UNIX).connect(chr(0) + 'own-NAME'); print('its own answers'); s.socket(s.AF_UNIX).connect(chr(0) + 'NAME'); print('that of others too')\"".replace("NAME", name)
        said = self.inside(ask)[1].splitlines()                   # an error may show the line of the program itself
        self.assertIn("its own answers", said)
        if ctypes.CDLL(None).syscall(ctypes.c_long(444), None, ctypes.c_size_t(0), ctypes.c_long(1)) >= 6:           # the version of landlock
            self.assertNotIn("that of others too", said)

    def test_what_is_left_in_the_background_ends_with_the_command(self):
        """A server or a loop of a helper would go on for days, and nobody would know whose it is."""
        self.project()
        self.put("new.py")
        copy = self.fenced() / "copies/opus"
        began = time.time()
        self.assertIn("started", self.inside("(sleep 4; echo late > late.txt) > /dev/null 2>&1 & echo started")[1])
        self.assertLess(time.time() - began, 4)
        time.sleep(max(began + 6 - time.time(), 0))
        self.assertFalse((copy / "late.txt").exists())

    def test_several_commands_at_once(self):
        """Several helpers work at the same time, and on a Mac every command has a proxy of its own."""
        self.project()
        self.put("new.py")
        self.fenced()
        ask = "sleep 3; python3 -c \"import threading, urllib.request as u, http.server as h; s = h.HTTPServer(('127.0.0.1', 0), h.SimpleHTTPRequestHandler); threading.Thread(target=s.serve_forever, daemon=True).start(); print(u.urlopen(f'http://127.0.0.1:{s.server_port}/app.py').status)\" 2> /dev/null"
        ask += "; curl -sS -m 30 -o /dev/null -w 'outside %{http_code}' https://example.com" * HOSTED          # nobody else has to be online for the tests
        answers = []
        threads = [threading.Thread(target=lambda: answers.append(self.inside(ask))) for _ in range(4)]
        for one in threads:
            one.start()
        for one in threads:
            one.join()
        for code, said in answers:
            self.assertEqual(code, 0, said)
            self.assertRegex(said, "(?m)^200$" + "(?s:.*)outside 200" * HOSTED)

    def test_a_command_that_is_stopped_takes_everything_along(self):
        """Claude Code ends a command that takes too long."""
        self.project()
        self.put("new.py")
        copy = self.fenced() / "copies/opus"
        process = subprocess.Popen(["bash", "-c", f"exec {self.written}echo > begun.txt; sleep 6; echo late > late.txt\nEND"], env=self.env, cwd=self.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(100):
            time.sleep(0.1)
            if (copy / "begun.txt").exists():
                break
        os.killpg(process.pid, 15)
        process.wait(20)
        time.sleep(7)
        self.assertEqual([p.name for p in copy.glob("*.txt")], ["begun.txt"])

    @unittest.skipUnless(LINUX, "only Linux has systemd, on a Mac there is never a limit")
    def test_a_helper_is_told_when_there_is_no_limit_of_memory(self):
        """systemd sets it, and in a container there may be none."""
        self.project()
        self.put("new.py")
        self.fenced()
        for env, silent in (({}, True), ({"XDG_RUNTIME_DIR": "/nowhere", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nowhere"}, False)):
            code, said = self.inside("cat /proc/self/cgroup", **env)
            self.assertEqual(code, 0, said)
            self.assertEqual("предела памяти здесь нет" not in said, silent and "run-" in said, said)

    def test_a_door_may_be_a_link(self):
        """So Docker Desktop leaves its socket. The sandbox does not start at all when it has to close a link, and then nobody has a fence."""
        home, door, copy = tempfile.TemporaryDirectory(dir=Path.home(), prefix=".recheck-test-"), socket.socket(socket.AF_UNIX), self.box / "run/copies/opus"
        self.addCleanup(self.clean, home)
        self.addCleanup(door.close)
        door.bind(f"{home.name}/real")
        door.listen()
        os.symlink(f"{home.name}/real", f"{home.name}/link")
        (copy / ".git").mkdir(parents=True)
        for file in (copy.with_name("opus.json"), copy.parents[1] / "run.json"):
            file.write_text("[]")
        self.addCleanup(shutil.rmtree, script().box.near(copy), ignore_errors=True)
        ask = "for name in real link; do python3 -c \"import socket; socket.socket(socket.AF_UNIX).connect('HOME/$name'); print('it', 'answers')\"; done; echo done".replace("HOME", home.name)
        for doors, answers in ((), 2 * LINUX), ((f"{home.name}/link",), 0):          # on a Mac all sockets of others are closed
            code = f"import sys, box, pathlib; box.DOORS += {doors!r}; sys.exit(box.run(pathlib.Path({str(copy)!r}), {ask!r}))"
            done = subprocess.run([sys.executable, "-B", "-c", code], cwd=SCRIPT.parent, env=self.env, capture_output=True, text=True)
            self.assertIn("done", done.stdout, done.stderr)
            self.assertEqual(done.stdout.count("it answers"), answers)

    def test_only_a_copy_is_open(self):
        """Whatever is named as the copy is open for writing as a whole. That of Codex is not for a helper: for it nobody has written down what is closed."""
        self.project()
        self.put("new.py")
        run = self.fenced()
        (run / "copies/codex").mkdir()
        (self.root / "copies/mine").mkdir(parents=True)
        (self.root / "copies/mine.json").write_text("[]")
        for place in (self.root, self.root / "copies/mine", run / "copies/codex", run / "copies", run):
            with self.subTest(place):
                done = subprocess.run([sys.executable, str(SCRIPT.with_name("box.py")), str(place)], input="echo x > new.txt", env=self.env, capture_output=True, text=True)
                self.assertIn("Это не копия", done.stderr)
                self.assertFalse((place / "new.txt").exists())


if __name__ == "__main__":
    unittest.main()
