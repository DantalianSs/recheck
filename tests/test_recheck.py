"""Checks of the helper script with a stand-in for Codex: python3 -m unittest discover tests, on Windows python -X utf8 -m unittest discover tests

No network, no real Codex, nothing outside temporary folders.
"""
import base64
import contextlib
import importlib.util
import io
import json
import os
import random
import re
import shlex
import shutil
import signal
import string
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

WINDOWS, MAC, LINUX = os.name == "nt", sys.platform == "darwin", sys.platform.startswith("linux")
BIN = "Scripts" if WINDOWS else "bin"             # where an environment of Python keeps its programs
HERE = Path(__file__).resolve().parent
for variable in subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True).stdout.split():
    os.environ.pop(variable, None)                # in a hook of git they name the project itself, and every git command of the tests would go there
SCRIPT = HERE.parent / "skill/scripts/recheck.py"
PROFILE = """# Project

## Профиль для ревью

- Где работает и кто пользуется: личный бот, один человек
- Худшее, что может случиться: пропадёт запись
- Можно ли исправить потом: да
- Критичный: {critical}
{more}
## Дальше

Другое.
"""


def script():
    """The script itself as a module."""
    spec = importlib.util.spec_from_file_location("recheck", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(module)
    return module


def npm(box, name, start):
    """How npm installs a program on Windows: a script of cmd that starts node with "start"."""
    inner = box / f"node_modules/{name}/bin/{name}.js"
    inner.parent.mkdir(parents=True, exist_ok=True)
    inner.write_text(start, encoding="utf-8")
    (box / f"{name}.cmd").write_text(f'@ECHO off\nSETLOCAL\nendLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\{name}\\bin\\{name}.js" %*\n')
    return str(box / f"{name}.cmd")


def link(path, target):
    """Windows links folders by junctions: a real link needs rights that not everybody has."""
    if WINDOWS and target.is_dir():
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(path), str(target)], check=True, capture_output=True)
    else:
        path.symlink_to(target)


class Case(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory(prefix="recheck-test-")
        self.addCleanup(self.clean, box)
        self.box = Path(box.name).resolve()
        self.root, self.fake = self.box / "work/project", self.box / "fake"
        self.root.mkdir(parents=True)
        self.fake.mkdir()
        self.plan()
        self.env = {**os.environ, "RECHECK_STATE": str(self.box / "state"), "RECHECK_CODEX": str(HERE / "fake_codex.py"), "FAKE_DIR": str(self.fake), "PYTHONDONTWRITEBYTECODE": "1", "CLAUDE_CODE_SESSION_ID": "", "CLAUDE_CONFIG_DIR": str(self.box / "claude"),
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        if WINDOWS:
            self.env["RECHECK_CODEX"] = npm(self.box / "npm", "codex", f"const p = require('child_process').spawnSync({json.dumps(sys.executable)}, [{json.dumps(self.env['RECHECK_CODEX'])}, ...process.argv.slice(2)], {{stdio: 'inherit'}}); process.exit(p.status);\n")

    def clean(self, box):
        """Windows does not delete a file while a program that has just been stopped still holds it."""
        for left in range(50, -1, -1):
            try:
                return box.cleanup()
            except PermissionError:
                if not WINDOWS or not left:
                    raise
                time.sleep(0.2)

    def closed_to_everybody(self, path):
        """Nobody can read this file until the test ends."""
        if WINDOWS:
            import ctypes
            ctypes.windll.kernel32.CreateFileW.restype = ctypes.c_void_p
            handle = ctypes.windll.kernel32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
            self.addCleanup(ctypes.windll.kernel32.CloseHandle, ctypes.c_void_p(handle))
        else:
            path.chmod(0)

    def home(self, path):
        return {"USERPROFILE" if WINDOWS else "HOME": str(path)}

    def plan(self, **what):
        (self.fake / "plan.json").write_text(json.dumps({"five": 1, "week": 7, **what}))

    def put(self, name, text="x = 1\n"):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_bytes(text.encode("utf-8"))      # line ends as they are: on Windows they would change

    def commit(self, *arguments, cwd=None):
        self.git("add", "-A", "-f", cwd=cwd)
        self.git("commit", "-qm", "more", *arguments, cwd=cwd)

    def bare(self, critical="нет", more="", **files):
        """A folder without git."""
        self.put("AGENTS.md", PROFILE.format(critical=critical, more=more))
        for name, text in files.items():
            self.put(name, text)

    def git(self, *arguments, cwd=None):
        return subprocess.run(["git", *arguments], cwd=cwd or self.root, env=self.env, check=True, capture_output=True, text=True, encoding="utf-8").stdout

    def project(self, critical="нет", more="", **files):
        """A project on its main branch with one commit."""
        self.git("init", "-q", "-b", "main")
        self.put("AGENTS.md", PROFILE.format(critical=critical, more=more))
        self.put("app.py", "def total(a):\n    return sum(a)\n")
        for name, text in files.items():
            self.put(name, text)
        self.git("add", "-A", "-f")
        self.git("commit", "-qm", "start")

    def call(self, *arguments, code=0, cwd=None):
        done = subprocess.run([sys.executable, str(SCRIPT), *map(str, arguments)], cwd=cwd or self.root, env=self.env, capture_output=True, text=True, encoding="utf-8", errors="surrogateescape", timeout=30 if LINUX else 180)        # only against a command that hangs: a slow machine of GitHub needs more than a minute for a change of 500 files
        self.assertEqual(done.returncode, done.returncode if code is None else code, f"{arguments[0]}: {done.stdout}\n{done.stderr}")
        return done.stdout + done.stderr

    def start(self, *arguments, cwd=None):
        self.said = self.call("start", *arguments, cwd=cwd)
        run = Path(self.said.split("Запуск: ")[1].splitlines()[0])
        (run / "request.md").write_text("Посчитай сумму")
        (run / "scenarios.md").write_text("1. сумма двух чисел")
        return run

    def settle(self):
        """The skill and its helper as README puts them into Claude Code."""
        for name, target in (("skills/recheck", SCRIPT.parents[1]), ("agents/recheck-judge.md", SCRIPT.parents[1] / "agents/recheck-judge.md")):
            (self.box / "claude" / name).parent.mkdir(parents=True, exist_ok=True)
            (self.box / "claude" / name).unlink(missing_ok=True)
            (self.box / "claude" / name).symlink_to(target)

    def seen(self):
        """What the last reviewer was shown."""
        return json.loads(sorted(self.fake.glob("seen-*"), key=lambda p: int(p.stem.split("-")[1]))[-1].read_text())

    def files(self):
        return [f for f in self.seen()["files"] if not f.startswith(".reviewer")]

    def line(self, words):
        """The line of the last start that begins with these words."""
        return next((line for line in self.said.splitlines() if line.startswith(words)), "")

    def tools(self, home, *folders, place="/nowhere", top=None):
        code = f"import importlib.util as u,json,pathlib; s=u.spec_from_file_location('r',{str(SCRIPT)!r}); m=u.module_from_spec(s); s.loader.exec_module(m); print(json.dumps(m.tools(pathlib.Path({str(place)!r}), pathlib.Path({str(home / 'work/mine')!r}))))"
        done = subprocess.run([sys.executable, "-c", code], env={**self.env, "RECHECK_CODEX": "codex", **self.home(home), "PATH": os.pathsep.join(str(home / f) for f in folders)}, capture_output=True, text=True)
        return [p[len(str(top or home)):].replace("\\", "/").replace(".EXE", ".exe").replace(".CMD", ".cmd") for p in json.loads(done.stdout) if p.startswith(str(top or home))]


class Boundaries(Case):
    def test_everything_since_the_main_branch(self):
        self.project()
        self.git("checkout", "-qb", "task")
        self.put("committed.py")
        self.git("add", "-A")
        self.git("commit", "-qm", "part one")
        self.put("app.py", "def total(a):\n    return sum(a) + 1\n")
        self.put("new.py")
        self.call("review", self.start())
        diff = self.seen()["diff"]
        for part in ("committed.py", "new.py", "+    return sum(a) + 1"):
            self.assertIn(part, diff)
        self.assertIn("чего нет в git: new.py", self.said)
        self.assertEqual(self.seen()["commits"], ["after", "before"])

    def test_a_task_that_is_already_in_main_needs_a_base(self):
        self.project()
        self.put("app.py", "changed = 1\n")
        self.git("commit", "-qam", "task")
        self.assertIn("--base", self.call("start", code=1))
        self.call("review", self.start("--base", "HEAD~1"))
        self.assertIn("+changed = 1", self.seen()["diff"])

    def test_files_may_be_named_in_two_goes(self):
        """A name that gets lost here would go unchecked without a word."""
        names = ["a.py", "b.py", "c.py"]
        self.project(**{name: "1\n" for name in names})
        for name in names:
            self.put(name, "2\n")
        for option in ("--paths", "--files"):
            with self.subTest(option):
                run = self.start(option, "a.py", option, "b.py")
                self.call("prepare", run, "opus")
                self.assertEqual(self.git("diff", "--name-only", "HEAD~1", "HEAD", cwd=run / "copies/opus").split(), names[:2])

    def test_other_edits_in_the_same_folder_are_not_shown_as_ours(self):
        self.project(**{"other/keep.py": "old = 1\n", "other/gone.py": "bye = 1\n"})
        self.put("mine/a.py", "mine = 1\n")
        self.put("other/keep.py", "foreign = 2\n")
        self.put("other/new.py", "foreign = 3\n")
        (self.root / "other/gone.py").unlink()
        self.call("review", self.start("--paths", "mine"))
        seen = self.seen()
        self.assertIn("mine = 1", seen["diff"])
        self.assertNotIn("other/", seen["diff"])
        self.assertIn("other/new.py", seen["files"])
        self.assertNotIn("other/gone.py", seen["files"])

    def test_files_without_git(self):
        self.put("AGENTS.md", PROFILE.format(critical="нет", more=""))
        self.put("tool.py", "tool = 1\n")
        self.put("helper.py", "helper = 1\n")
        self.put("lib/part.py", "part = 1\n")
        self.put("notes.md", "personal\n")
        self.put("table.csv", "personal\n")
        self.assertIn("--files", self.call("start", code=1))
        self.assertIn("по именам", self.call("start", "--files", ".", code=1))
        run = self.start("--loop", "--files", "tool.py", "lib", "table.csv")
        self.assertIn("похоже на личное или секрет: table.csv", self.said)
        self.call("review", run)
        self.assertEqual([f for f in self.seen()["files"] if not f.startswith(".reviewer")], ["lib/part.py", "tool.py"])
        self.assertIn("+tool = 1", self.seen()["diff"])
        self.put("tool.py", "tool = 2\n")
        self.put("helper.py", "helper = 2\n")                     # not named at the start, but the fix went there
        self.call("close", run, "--scenarios", "1/1", "--fixed", "tool.py::x", "helper.py::y")
        self.call("review", run)
        self.assertIn("+tool = 2", self.seen()["diff"])
        self.assertIn("+helper = 2", self.seen()["diff"])
        self.assertNotIn("notes.md", self.seen()["objects"])

    def test_started_from_a_subfolder_and_from_a_worktree(self):
        self.project(**{"src/a.py": "a = 1\n"})
        other = self.box / "work/second tree"
        self.git("worktree", "add", "-qb", "task", str(other))
        (other / "src/a.py").write_text("a = 2\n")
        run = self.start("--paths", "a.py", cwd=other / "src")
        self.call("review", run)
        self.assertIn("+a = 2", self.seen()["diff"])

    def test_a_base_that_moved_on_is_not_our_change(self):
        self.project(**{"other.py": "a = 1\n"})
        self.git("branch", "develop")
        self.git("checkout", "-qb", "task")
        self.put("mine.py")
        self.commit()
        self.git("checkout", "-q", "develop")
        self.put("other.py", "a = 2\n")
        self.commit()
        self.git("checkout", "-q", "task")
        self.start("--base", "develop")
        self.assertIn("Файлы: mine.py", self.said)
        self.assertNotIn("other.py", self.said)

    def test_what_others_change_after_the_start_is_not_ours(self):
        self.project(**{"other.py": "a = 1\n"})
        self.put("mine.py", "mine = 1\n")
        run = self.start("--paths", "mine.py")
        self.put("other.py", "foreign = 1\n")
        self.call("review", run)
        self.assertIn("mine = 1", self.seen()["diff"])
        self.assertNotIn("foreign", self.seen()["diff"])

    def test_what_git_was_told_to_overlook(self):
        self.project(**{"api/a.py": "a = 1\n", "client/b.py": "b = 1\n", "config.py": "password = ''\n"})
        self.git("sparse-checkout", "set", "--cone", "api")
        self.put("api/a.py", "a = 2\n")
        self.git("update-index", "--assume-unchanged", "config.py")
        self.put("config.py", "password = 'mine'\n")
        run = self.start()
        self.call("review", run)
        self.assertNotIn("client/b.py", self.seen()["diff"])       # not deleted, only not checked out
        self.assertNotIn("mine", self.seen()["diff"])
        self.assertIn("config.py", self.line("Помечены в git как неизменные"))
        self.assertIn("снимок не знает", self.call("undo", run, "config.py", code=1))
        self.assertEqual((self.root / "config.py").read_text(), "password = 'mine'\n")

    def test_a_change_in_the_very_second_of_the_commit(self):
        self.project()
        for n in range(3):
            self.put("app.py", f"x = {n}\n")
            self.commit()
            self.put("app.py", f"y = {n}\n")                      # the same size, the same second: git itself has to look inside
            self.call("review", self.start())
            self.assertIn(f"+y = {n}", self.seen()["diff"])

    def test_a_project_before_its_first_commit(self):
        self.git("init", "-q")
        self.bare(**{"tool.py": "tool = 1\n"})
        self.git("add", "tool.py")
        self.put("tool.py", "tool = 2\n")
        self.call("review", self.start("--files", "tool.py"))
        self.assertIn("+tool = 2", self.seen()["diff"])

    def test_all_worktrees_share_the_profile_and_the_memory(self):
        self.project()
        self.put("AGENTS.md", "# Work project\n")
        self.commit()
        Path(self.call("start", code=1).split("репозитория в ")[1].split("/profile.md")[0], "profile.md").write_text(PROFILE.format(critical="нет", more=""))
        self.put("new.py")
        run = self.start()
        self.call("review", run)
        self.call("reject", run, "--place", "a.py::x", "--what", "мелочь", "--why", "редко")
        other = self.box / "work/second"
        self.git("worktree", "add", "-qb", "task", str(other))
        (other / "new.py").write_text("x = 1\n")
        self.assertIn("мелочь", self.call("review", self.start(cwd=other), cwd=other))

    def test_no_profile_no_run(self):
        self.project()
        self.put("AGENTS.md", "# Project\n")
        self.assertIn("Нет профиля", self.call("start", code=1))
        self.put("AGENTS.md", "## Профиль для ревью\n\nпросто бот\n")
        self.assertIn("нет строк", self.call("start", code=1))
        self.assertEqual(list((self.box / "state").glob("*/runs/*")), [])

    def test_profile_outside_the_project(self):
        self.project()
        self.put("AGENTS.md", "# Work project\n")
        said = self.call("start", code=1)
        Path(said.split("репозитория в ")[1].split("/profile.md")[0], "profile.md").write_text(PROFILE.format(critical="да", more=""))
        self.start()
        self.assertIn("критичный проект", self.said)

    def test_home_folder_is_refused(self):
        self.git("init", "-q")
        link(self.box / "link", self.root)
        for home in (self.root, self.box / "link"):
            self.env.update(self.home(home))
            self.assertIn("домашняя папка", self.call("start", "--files", ".", code=1))


class Closed(Case):
    def test_secrets_reasons_and_papers_do_not_reach_the_reviewer(self):
        self.project(more="- Закрыть от проверяющего: *.sql, `samples/`, нетакого\n", **{
            ".env": "TRACKED=1\n", "docs/records.md": "why\n", "docs/records/core.md": "why\n", "docs/plan.md": "why\n", "docs/guide.md": "how\n",
            "dump/x.sql": "secret rows\n", "samples/deep/one.py": "secret = 1\n", ".env.example": "KEY=\n", "logo.png": "tracked picture\n"})
        self.put(".env.local", "TOKEN=1\n")
        self.put("scan [1].PDF", "passport\n")
        self.put("table.csv", "money\n")
        self.put("new.py")
        self.call("review", self.start())
        seen = self.seen()
        self.assertEqual([f for f in seen["files"] if not f.startswith(".reviewer")], [".env.example", "AGENTS.md", "app.py", "docs/guide.md", "logo.png", "new.py"])
        for name in ("records", "plan.md", ".sql", "samples", "scan", "table.csv", ".env.local"):
            self.assertNotIn(name, seen["objects"])
        self.assertIn("scan [1].PDF", self.said)
        self.assertIn("ничего не закрыли, проверь написание: нетакого", self.said)

    def test_everybody_is_asked_what_is_changed_outside_the_project(self):
        """Nobody has found the test that wiped the folder of a running program until this was asked."""
        self.project()
        self.put("new.py")
        run = self.start()
        self.call("prepare", run, "opus")
        for text in ((run / "task-opus.md").read_text(encoding="utf-8"), (SCRIPT.parents[1] / "prompts/judge-fixes.md").read_text(encoding="utf-8")):
            self.assertRegex(text, r"[чЧ]то код и тесты меняют за пределами проекта")
        self.call("review", run)
        self.assertNotIn("Песочницы здесь нет", self.seen()["task"])
        self.assertIn("Сети нет.", self.seen()["task"])
        self.call("prepare", run, "builder")
        for name in ("opus", "builder"):
            self.assertNotRegex((run / f"task-{name}.md").read_text(encoding="utf-8"), "[Сс]ети нет")
        for text in (*(run / f"task-{name}.md" for name in ("opus", "builder")), *(SCRIPT.parents[1] / f"prompts/judge-{name}.md" for name in ("triage", "plan", "fixes"))):
            self.assertRegex(text.read_text(encoding="utf-8"), r"Песочницы здесь нет: .* прочитай, что они удаляют и меняют\..*всё равно назови")         # a warning in place of the question: then the reviewer took care of himself and named the dangerous test no more

    def test_a_document_that_is_checked_is_shown_and_the_other_records_are_not(self):
        records = {"docs/records/specs/T-1.md": "old rule\n", "docs/records/core.md": "why\n", "docs/plan.md": "why\n", ".env": "KEY=1\n"}
        self.project(**records)
        self.put("docs/records/specs/T-1.md", "new rule\n")
        self.put("docs/records/core.md", "another reason\n")
        spec = "docs/records/specs/T-1.md"
        run = self.start("--open", spec)
        self.assertIn(f"Файлы: {spec}\nПуть: текст", self.said)
        self.assertIn(f"открыты по имени: {spec}\n", self.said)
        self.call("prepare", run, "builder")
        copy = run / "copies/builder"
        self.assertIn("-old rule\n+new rule", self.git("diff", "HEAD~1", "HEAD", cwd=copy))
        self.assertEqual(self.git("ls-files", cwd=copy).split(), ["AGENTS.md", "app.py", spec])
        self.assertIn("--open ФАЙЛ", self.call("start", code=1))
        self.git("add", "-A")
        self.git("commit", "-qm", "the spec is in the main branch already")
        self.assertIn("--files ФАЙЛ", self.call("start", "--open", spec, code=1))                          # nothing new in it
        run = self.start("--files", spec, "--open", spec)
        self.call("prepare", run, "builder")
        self.assertIn("+new rule", self.git("diff", "HEAD~1", "HEAD", cwd=run / "copies/builder"))

    def test_only_a_record_that_is_checked_itself_is_opened(self):
        self.project(**{"docs/records/T-1.md": "rule\n", ".env": "KEY=1\n", "README.md": "how\n"})
        self.put("docs/records/T-1.md", "new rule\n")
        self.put(".env", "KEY=2\n")
        for names in (["docs/records"], [".env"], ["docs/records/T-1.md", ".env"], ["docs/records/T-1.md", "--hide", "docs/records"]):
            with self.subTest(names=names):                       # a folder, a secret, what the owner has closed
                self.assertIn("Открыть нельзя", self.call("start", "--open", *names, code=1))
                self.assertEqual(list((self.box / "state").glob("*/runs/*")), [])         # what has been begun is gone: on Windows the files of git are read-only
        self.assertIn("Нет в проекте", self.call("start", "--open", "docs/records/T-2.md", code=1))
        self.put("README.md", "how it works\n")
        self.start("--paths", "README.md", "--open", "docs/records/T-1.md")
        self.assertIn("Файлы: README.md, docs/records/T-1.md\nПуть: текст", self.said)
        self.put("app.py", "x = 1\n")                             # for a review of code it is the reasons of the author
        self.assertIn("отдельным запуском", self.call("start", "--paths", "app.py", "--open", "docs/records/T-1.md", code=1))

    def test_a_list_of_files_opens_no_record(self):               # "name what is yours" is no wish to have it checked
        self.project(**{"docs/records.md": "why\n", "README.md": "how\n"})
        self.put("docs/records.md", "the reason of the author\n")
        self.put("README.md", "how it works\n")
        self.put("app.py", "x = 1\n")
        for option in ("--paths", "--files"):
            for name in ("app.py", "README.md"):
                with self.subTest(option=option, name=name):
                    run = self.start("--loop", option, name, "docs/records.md")
                    self.assertIn("закрыто от проверяющего: docs/records.md", self.said)
                    self.call("review", run)
                    seen = self.seen()
                    self.assertNotIn("docs/records.md", seen["files"])
                    self.assertNotIn("the reason", seen["diff"])

    def test_a_named_document_is_shown_under_its_former_name_too(self):
        self.project(**{"docs/records/old.md": "one\ntwo\nthree\n"})
        self.git("mv", "docs/records/old.md", "docs/records/new.md")
        run = self.start("--open", "docs/records/old.md", "docs/records/new.md")
        self.call("prepare", run, "builder")
        self.assertIn("docs/records/{old.md => new.md}", self.git("diff", "--stat", "-M", "HEAD~1", "HEAD", cwd=run / "copies/builder"))

    def test_a_record_is_opened_without_git_next_to_what_it_speaks_of(self):
        self.bare(**{"docs/records/T-1.md": "run tool.py\n", "docs/records/core.md": "why\n", "tool.py": "x = 1\n"})
        run = self.start("--files", "tool.py", "--open", "docs/records/T-1.md")
        self.call("prepare", run, "builder")
        self.assertEqual(self.git("ls-files", cwd=run / "copies/builder").split(), ["docs/records/T-1.md", "tool.py"])
        self.start("--open", "docs/records/T-1.md")
        self.assertIn("Файлы: docs/records/T-1.md\nПуть: текст", self.said)

    def test_plans_are_closed_and_pages_about_a_plan_are_not(self):
        pages = ["content/plan-pro.md", "content/plants.md", "content/plants/rose.md", "decisions-tree.md"]
        self.project(**{name: "why\n" for name in ("PLAN.md", "PLAN2.md", "PLANNING.md", "PLAN/step.md", "DECISIONS.md", *pages)})
        self.put("new.py")
        self.call("review", self.start())
        self.assertEqual(self.files(), ["AGENTS.md", "app.py", *pages, "new.py"])

    def test_signed_in_files_are_closed_even_in_git(self):
        names = ["storage_state.json", "e2e/storageState.json", "Site.HAR", "bot.session", "cookies.txt", "serviceAccountKey.json", "id_ecdsa", "config/secrets.yml", "infra/main.tfstate", ".git-credentials"]
        self.project(**{n: "signed in\n" for n in names[::2]})
        for n in names[1::2]:
            self.put(n, "signed in\n")
        self.put("tokens.json", "colours\n")                      # design tokens, an ordinary file
        self.put("session.py")
        self.call("review", self.start())
        self.assertEqual([f for f in self.seen()["files"] if not f.startswith(".reviewer")], ["AGENTS.md", "app.py", "session.py", "tokens.json"])
        for n in names:
            self.assertNotIn(n, self.seen()["objects"])

    def test_names_and_folders_of_secrets(self):
        names = [".envrc", ".env-prod", ".envs/prod", "secrets/db_password", "secrets/deep/api.yaml", ".aws/credentials", ".docker/config.json", "credentials.yml", "Secret.json", ".secrets", ".vault_pass", ".dev.vars",
                 "terraform.tfvars", "kubeconfig", "x-firebase-adminsdk-1.json", "gcp-key.json", "local.settings.json", "wp-config.php", "password.txt", "app.db3", "state.db-wal", "playwright/.auth/user.json", ".env.template", ".env.dist", "test/cacert.pem", "profile/Cookies", "profile/Cookies-wal", "profile/Login Data", "profile/Login Data For Account-journal", "profile/Web Data-shm",
                  "profile/logins-backup.json", "profile/Safe Browsing Cookies", "profile/Account Web Data", "profile/Local State", "signedInUser.json", "Cookies.binarycookies", "app.db.bak", "bot.session-wal",
                  "server.key.bak", "auth.json.old", "credentials.json.bak", "logins.json.bak", "profile/Local State.bak", "app.sqlite.backup", "app.db.1", "app.db-wal.old", "app.db.2.gz", "app.db~",
                  ".docker/config.json.bak", "secrets/prod.sql.gz", ".env.example.old", "login.keychain-db", "old.keychain", "ios/Secrets.xcconfig", "ios/Secrets-Debug.plist", "ios/app.mobileprovision"]
        plain = ["secrets/manager.py", "src/credentials/service.py", "credentials.py", "keyboard.json", ".env.sample", "cookies.py", "cookies-policy.html", "web data.py", "session.py", "sql.db.py", "auth.py.orig", "notes.old", "changelog.1.gz", "libkey.so.1", "storage/framework/state/x.json", "schema.sqlite.sql", "ios/Info.plist", "ios/Debug.xcconfig", "keychain.swift"]
        self.project(**{n: "tracked\n" for n in names + plain})
        self.put("new.py")
        self.call("review", self.start())
        self.assertEqual(self.files(), sorted(["AGENTS.md", "app.py", "new.py", *plain]))
        for n in names:
            self.assertNotIn(n, self.seen()["objects"])
        self.setUp()                                               # and the same names when git does not know them
        self.project()
        for n in [*names, "new.py"]:
            self.put(n, "new\n")
        self.call("review", self.start())
        self.assertEqual(self.files(), ["AGENTS.md", "app.py", "new.py"])

    def test_a_secret_inside_the_change_is_named(self):
        self.project(**{"secrets/api.yaml": "a: 1\n"})
        self.put("secrets/api.yaml", "a: 2\n")
        self.put("new.py")
        self.start()
        self.assertIn("secrets/api.yaml", self.line("Есть в изменении, но закрыто"))

    def test_what_is_encrypted_in_git_stays_closed(self):
        for rule in (".gitattributes", ".git/info/attributes"):
            with self.subTest(rule=rule):
                self.setUp()
                self.project(**{"private.cfg": "password\n", "former.cfg": "password\n"})       # in git they are open: the rule came later, in this very task
                self.git("rm", "-q", "former.cfg")
                self.git("config", "filter.git-crypt.clean", "tr a-z n-za-m")
                self.put(rule, "*.cfg filter=git-crypt\n")
                self.put("private.cfg", "password too\n")
                self.put("fresh.cfg", "password three\n")
                self.put("new.py")
                run = self.start("--loop")
                self.assertIn("private.cfg", self.line("Есть в изменении, но закрыто"))
                self.assertIn("fresh.cfg", self.line("Закрыто, потому что"))
                (self.root / rule).unlink()                        # the rule goes away: what was closed stays closed to the end
                self.call("review", run)
                self.assertNotIn("password", self.seen()["diff"])
                self.assertFalse({"private.cfg", "fresh.cfg", "former.cfg"} & {*self.seen()["objects"]})
                (self.root / "private.cfg").unlink()
                self.call("undo", run, "private.cfg")
                self.assertEqual((self.root / "private.cfg").read_text(), "password too\n")
                self.put("app.py", "y = 1\n")
                (self.root / "private.cfg").unlink()
                self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::y")
                self.call("review", run)
                self.assertNotIn("password", self.seen()["diff"])

    def test_what_is_encrypted_stays_closed_without_git_too(self):
        self.bare(**{".gitattributes": "*.cfg filter=git-crypt\n", "private.cfg": "password\n", "new.py": "x = 1\n"})
        self.call("review", self.start("--files", "private.cfg", "new.py"))
        self.assertEqual(self.files(), ["new.py"])

    def test_git_decides_by_what_it_tracks_now(self):
        self.project(**{".gitignore": "data/*\n!data/*.csv\nforced.py\n", "scan.pdf": "public\n"})
        self.git("checkout", "-qb", "task")
        for name in ("tests/rates.csv", "src/vendor/model.py", "forced.py"):
            self.put(name, "task = 1\n")
        self.commit()
        self.put("staged.csv", "task = 1\n")
        self.git("add", "staged.csv")
        self.git("rm", "-q", "--cached", "scan.pdf")
        self.put("scan.pdf", "personal\n")                        # no longer in git: a paper of the user
        self.put("data/clients.csv", "personal\n")                # let in by .gitignore, still not in git
        self.put("lib/vendor/own.py", "task = 1\n")               # a folder of that name, but not made by a package manager
        self.call("review", self.start())
        self.assertEqual(self.files(), [".gitignore", "AGENTS.md", "app.py", "forced.py", "lib/vendor/own.py", "src/vendor/model.py", "staged.csv", "tests/rates.csv"])
        self.assertNotIn("personal", self.seen()["diff"])
        for name in ("scan.pdf", "data/clients.csv"):
            self.assertIn(name, self.line("Закрыто, потому что"))

    def test_outside_git_only_texts_of_a_sane_size(self):
        self.project()
        for kind in "tiff bmp heif avif psd rtf epub pages xlsm tar.xz tar.bz2 zst webm mkv vcf ics".split():
            self.put(f"pers/a.{kind}", "personal\n")
        (self.root / "pers/unknown.kind").write_bytes(b"personal \0\1\2")
        self.put("pers/dump.sql", "personal\n" * 200_000)
        self.put("pers/hidden.py", "personal\n")
        self.closed_to_everybody(self.root / "pers/hidden.py")
        (self.root / "pers/link").symlink_to(self.fake / "plan.json")
        self.put("new.py")
        self.call("review", self.start())
        self.assertEqual(self.files(), ["AGENTS.md", "app.py", "new.py"])
        self.assertIn("pers/ (20)", self.line("Закрыто, потому что"))

    def test_dependencies_obey_the_same_rules(self):
        self.project(more="- Закрыть от проверяющего: data, third/vendor, node_modules/ours\n", **{".gitignore": "node_modules\n.venv\n/vendor\n", "third/vendor/acme/private.py": "s = 1\n"})
        for name in ("vendor/autoload.php", "vendor/acme/a.php", "vendor/acme/.env", "vendor/scan.pdf", "node_modules/pkg/data/tz.json", "node_modules/pkg/logo.png", "node_modules/pkg/server.key",
                     "node_modules/ours/x.js", ".venv/lib/python3/site-packages/certifi/cacert.pem"):
            self.put(name)
        for name in ("node_modules/ours-too/dump.sql", "node_modules/ours-too/dump.sql.gz", "node_modules/ours-too/old.sql.1", "node_modules/ours-too/people-1.csv", "node_modules/ours-too/data.json", "node_modules/ours-too/data/iris.csv", "node_modules/ours-too/maps/a.csv", "node_modules/ours-too/maps/b.zip",
                     "node_modules/.cache/babel/app.json"):
            self.put(name)
        self.put("new.py")
        self.call("review", self.start("--hide", "*.sql*", "*.json", "people*", "maps/*", "maps/*.*"))   # "*.json" for packages as well would leave them without package.json
        self.assertEqual(self.files(), [".gitignore", ".venv/lib/python3/site-packages/certifi/cacert.pem", "AGENTS.md", "app.py", "new.py", "node_modules/ours-too/data.json", "node_modules/ours-too/data/iris.csv", "node_modules/ours-too/maps/a.csv", "node_modules/ours-too/maps/b.zip", "node_modules/pkg/data/tz.json", "node_modules/pkg/logo.png",
                                        "vendor/acme/a.php", "vendor/autoload.php"])
        for name in ("node_modules", ".venv", "vendor"):
            self.assertIn(name, self.line("Зависимости войдут"))

    def test_links_of_dependencies_never_lead_back_into_the_project(self):
        self.project(**{".gitignore": ".venv\n", "saved/a.js": "a\n", "scripts/run": f"#!{self.root}/.venv/bin/python\n"})
        self.put("saved/.env", "KEY=only copy\n")
        (self.root / "node_modules").symlink_to(self.root / "saved", target_is_directory=True)
        self.commit()
        self.git("rm", "-q", "--cached", "saved/.env")
        self.put(".venv/pyvenv.cfg", "home = /usr/bin\n")
        link(self.root / ".venv" / BIN, self.root / "scripts")
        self.put("new.py")
        before = sorted(str(p) for p in self.root.rglob("*") if ".git/" not in str(p))
        run = self.start()
        self.call("prepare", run, "opus")
        self.assertEqual((self.root / "saved/.env").read_text(), "KEY=only copy\n")
        self.assertEqual((self.root / "scripts/run").read_text(), f"#!{self.root}/.venv/bin/python\n")
        self.assertEqual(sorted(str(p) for p in self.root.rglob("*") if ".git/" not in str(p)), before)
        self.assertEqual((run / "copies/opus/node_modules/a.js").resolve(), run / "copies/opus/saved/a.js")
        self.assertEqual((run / "copies/opus/scripts/run").read_text(), f"#!{self.root}/.venv/bin/python\n")      # the code to check is shown as it is

    def test_without_git_dependencies_have_to_be_named(self):
        self.bare(**{"tool.py": "x = 1\n", "node_modules/a.js": "a\n", "vendor/autoload.php": "a\n", "vendor/passport.pdf": "p\n"})
        self.call("review", self.start("--files", "tool.py"))
        self.assertEqual(self.files(), ["tool.py"])
        self.call("review", self.start("--files", "tool.py", "node_modules"))
        self.assertEqual(self.files(), ["node_modules/a.js", "tool.py"])

    def test_patterns_mean_what_people_write(self):
        names = ["apps/web/keys/x.txt", "cred.sql", "deep/er/cred.sql", "samples/deep/two.py", "samples/one.py", "z/api/keys/y.py", "z/keys/extra/x.py"]
        self.project(**{".gitignore": "ignored/\n", **{n: "s\n" for n in names}})
        self.put("ignored/a.txt")
        self.put("new.py")
        for pattern, closed in (("./samples", names[3:5]), ("samples/", names[3:5]), ("samples/**", names[3:5]), ("samples/**/*.py", names[3:5]), ("**/*.sql", names[1:3]), ("apps/**/keys/*", names[:1]), ("apps/**/web", names[:1]), ("z/**/keys/**/*.py", names[5:]),
                                ("samples", names[3:5]), ("*.sql", names[1:3]), ("*.SQL", names[1:3]), ("Samples", names[3:5]), ("s?mples/one.py", names[4:5])):
            with self.subTest(pattern=pattern):
                self.call("review", self.start("--hide", pattern))
                self.assertEqual([n for n in names if n not in self.files()], closed)
                self.assertNotIn("ничего не закрыли", self.said)
        if WINDOWS:
            self.call("review", self.start("--hide", "samples\\deep"))
            self.assertEqual([n for n in names if n not in self.files()], names[3:4])
        self.start("--hide", "ignored", "./nothing/**/*.py")
        self.assertIn("проверь написание: nothing/**/*.py", self.said)

    def test_hide_may_be_written_twice(self):
        self.project(**{f"{folder}/a.py": "s\n" for folder in ("first", "second", "third", "fourth")})
        self.put("new.py")
        self.call("review", self.start("--hide", "first", "--hide", "second"), "--hide", "third", "--hide", "fourth")
        self.assertEqual([f for f in self.files() if "/" in f], [])

    def test_every_file_is_named_before_it_is_shown(self):
        self.project()
        self.put("new.py")
        self.put("docs/plan.md", "why\n")
        self.put("samples/a.py")
        for n in range(30):
            self.put(f"z{n:02}.py")
        self.put("table.csv", "personal\n")
        run = self.start("--loop", "--hide", "samples")
        for name in ("docs/plan.md", "samples/a.py", "table.csv"):
            self.assertIn(name, self.line("Закрыто, потому что"))
        self.assertIn("z29.py", (run / "outside.txt").read_text())
        self.put("late.json", "{}\n")
        self.put("later.py")
        for command in (("prepare", run, "opus"), ("review", run), ("review", run)):       # nobody has looked at the warning yet
            self.assertIn("late.json", self.call(*command, code=1))
        self.assertIn("later.py", self.call("review", run, "--hide", "late.json", code=1))
        self.put("last.py")
        said = self.call("review", run, "--seen", code=1)          # agreed to what was named, and this one was not
        self.assertIn("last.py", said)
        self.assertNotIn("later.py", said)
        self.assertEqual(list(self.fake.glob("seen-*")), [])
        self.call("review", run, "--seen")
        self.assertNotIn("late.json", self.files())
        self.assertIn("later.py", self.files())
        self.put("app.py", "y = 1\n")
        self.put("export/customers.json", "{}\n")
        self.git("add", "table.csv")                               # was closed at the start, now git has it
        said = self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::y")
        self.assertIn("export/customers.json", said)
        self.assertIn("table.csv", said)
        self.call("review", run)
        self.assertIn("table.csv", self.files())

    def test_instructions_go_without_the_reasons(self):
        self.project(more="\n## Как работать\n\nТесты: make test\n\n## Записи\n\nПрочитай записи.\n\n```\n# not a heading\n```\n\n### Для всего проекта\n\n- Решение. Так быстрее.\n")
        self.put("web/CLAUDE.md", "##\t**Записи:** ##\n\n- Решение. Так быстрее.\n\n# Web\n\n")
        self.put("new.py")
        run = self.start("--loop")
        self.call("prepare", run, "opus")
        text = (run / "copies/opus/AGENTS.md").read_text()
        for part in ("# Project", "make test", "## Дальше\n\nДругое."):
            self.assertIn(part, text)
        for part in ("Критичный", "пропадёт запись", "Записи", "Так быстрее", "not a heading"):
            self.assertNotIn(part, text)
        self.assertEqual((run / "copies/opus/web/CLAUDE.md").read_text(), "# Web\n\n")
        self.assertIn("Так быстрее", (self.root / "AGENTS.md").read_text())
        self.call("review", run)
        self.put("AGENTS.md", (self.root / "AGENTS.md").read_text().replace("Так быстрее", "Так надёжнее"))
        self.call("close", run, "--scenarios", "1/1", "--fixed", "AGENTS.md::Записи")
        self.assertIn("Круги закончены", self.call("review", run, code=1))      # nothing a reviewer could look at

    def test_a_package_made_from_the_project_is_closed_like_the_project(self):
        """Every file of it is judged by the place it came from. What others have made stays, whatever its name, and so does what is built: without it nothing starts."""
        site, built = ".venv/lib/python3.12/site-packages", "_speed.cpython-312-x86_64-linux-gnu.so"
        self.project(more="- Закрыть от проверяющего: samples, src/app/gone.py, src/keys, src/single.py, config/*.json, packages/core/conf.js, packages/core/private, parts/two/acme/two/conf.py, data\n", **{
            ".gitignore": ".venv\nnode_modules\n/vendor/*\n!/vendor/.gitkeep\nprivate/\ndist/\n_version.py\n*_pb2.py\n*.so\n*.xlsx\nlocal.*\npackages/**/index.js\nsix.py\n", "src/app/__init__.py": "", "src/app/main.py": "a = 1\n", "src/app/gone.py": "P = 1\n", "src/app/old.py": "o = 1\n",
            "src/app/taken_out.py": "P = 1\n", "src/app/settings.py": "P = 1\n", "examples/app/settings.py": "s = 1\n", "samples/app/main.py": "m = 1\n", "samples/util/settings.py": "P = 1\n", "samples/util/__init__.py": "", "src/keys/__init__.py": "", "src/keys/settings.py": "P = 1\n",
            "src/single.py": "s = 1\n", "tools/run.py": "r = 1\n", "samples/run.py": "z = 1\n", "src/app/clients/util/__init__.py": "", **{f"parts/one/acme/one/{name}.py": "" for name in "abc"}, "parts/two/acme/two/a.py": "", "parts/two/acme/two/conf.py": "P = 1\n", "config/README.md": "how\n", "config/production.json": "{}", "packages/core/package.json": '\ufeff{"name": "@acme/core-lib"}', "packages/core/composer.json": '{"name": "acme/core"}', "packages/core/conf.js": "new\n"})
        for path, text in {"src/app/private/data.py": "P = 1\n", "src/app/local.py": "P = 1\n", "src/app/clients.xlsx": "P\n", "src/app/_version.py": "v = 1\n", "src/app/api_pb2.py": "g = 1\n", f"src/app/{built}": "\0", "packages/core/dist/main.js": "d\n", "packages/core/dist/words.json": "w\n", "packages/core/index.js": "i\n", "packages/core/scan.pdf": "P\n", "scripts/six.py": "own = 1\n"}.items():
            self.put(path, text)
        closed = {**{f"{site}/{name}": "P = 0\n" for name in ("app/gone.py", "app/taken_out.py", "app/local.py", "app/clients.xlsx", "app/private/data.py", "app/private/deep/more.py", "keys/__init__.py", "keys/settings.py", "keys/former.py", "single.py", "acme/two/conf.py")},
                  **{f"{package}/{name}": "old\n" for package in ("node_modules/@acme/core-lib", "vendor/acme/core") for name in ("conf.js", "scan.pdf", "private/former.js", "index.js")}}
        theirs = [f"{site}/util/__init__.py", f"{site}/util/settings.py", f"{site}/util/data/zones.txt", f"{site}/six.py"]
        open_ = {**{f"{site}/{name}": "" for name in ("app/__init__.py", "app/main.py", "app/old.py", "app/former.py", "app/_version.py", "app/api_pb2.py", f"app/{built}", "acme/one/a.py", "acme/one/b.py", "acme/one/c.py", "acme/two/a.py", "util-1.0.dist-info/METADATA")}, **{name: "" for name in theirs},
                 f"{site}/util-1.0.dist-info/RECORD": "".join(f"{name[len(site) + 1:]},sha256=x,1\r\n" for name in theirs), f"{site}/app-1.0.dist-info/direct_url.json": '{"dir_info": {}, "url": "file:///home/a/project"}', f"{site}/app-1.0.dist-info/RECORD": "app/gone.py,sha256=x,1\r\n",
                 "node_modules/@acme/core-lib/package.json": '{"name": "@acme/core-lib"}', "node_modules/@acme/core-lib/dist/main.js": "d\n", "node_modules/@acme/core-lib/dist/words.json": "w\n", "node_modules/config/package.json": '{"name": "config"}', "node_modules/config/README.md": "theirs\n",
                 f"{site}/run.py": "r = 1\n", "vendor/autoload.php": "<?php\n", "vendor/composer/installed.json": "[]", "vendor/acme/core/composer.json": '{"name": "acme/core"}'}
        for path, text in {**closed, **open_}.items():
            self.put(path, text)
        (self.root / ".gitignore").write_text((self.root / ".gitignore").read_text() + "taken_out.py\n")
        self.git("rm", "-q", "src/app/gone.py", "src/app/old.py")
        self.git("rm", "-q", "--cached", "src/app/taken_out.py")
        self.put("new.py")
        self.call("review", self.start())
        self.assertEqual([f for f in self.files() if f.startswith((".venv", "node_modules", "vendor"))], sorted(open_))

    def test_a_closed_text_is_closed_whoever_has_put_it_among_the_packages(self):
        """A wheel that pip has taken by its name, a package called otherwise than its folder, yarn that copies all there is and the history too: through none of them does a closed file come back.
        Nor does what the reviewer is shown otherwise than it lies on the disk: a password that a filter takes out, local changes, the file behind a link."""
        (self.box / "gitconfig").write_text('[filter "strip"]\n\tclean = sed s/=.*/=/\n\tsmudge = cat\n')
        self.env["GIT_CONFIG_GLOBAL"] = str(self.box / "gitconfig")
        site, compiled = ".venv/lib/python3.12/site-packages", '"use strict";\nObject.defineProperty(exports, "__esModule", { value: true });\n'
        self.project(more="- Закрыть от проверяющего: src/actual/secret.py, packages/core/settings.js, mine.js, legacy\n", **{
            ".gitignore": ".venv\nnode_modules\n*.csv\nlocal.*\nprivate/\nlib/\nout/\n/src/types.js\n/old/same.py\n/packages/core/dist-cjs/*\n/packages/core/made.js\n/packages/debug/index.js\ndistricts/\n", ".gitattributes": "filtered.py filter=strip\n", "package.json": '{"name": "whole"}', "index.js": "1\n", "mine.js": "new\n", "example/package.json": "{}", "src/types.ts": "export type A = 1\n",
            "src/actual/secret.py": "S = 1\n", "demo/mapped/secret.py": "shown = 1\n", "src/pkg/__init__.py": "p = 1\n", "src/pkg/quiet.py": "q = 1\n", "src/pkg/same.py": "s = 1\n", "src/pkg/calm.py": "c = 1\n", "src/pkg/filtered.py": "PW = 'x'\n", "src/pkg/plain/filtered.py": "PW =\n", "legacy/__init__.py": "\n", "common/tool.py": "t = 1\n",
            "packages/core/package.json": '{"name": "@me/core"}', "packages/core/index.js": "1\n", "packages/core/settings.js": "newest\n", "packages/core/made.ts": "1\n", "packages/debug/package.json": '{"name": "@me/debug"}', "packages/debug/index.ts": "1\n", "src/pkg/distributors/__init__.py": "d = 1\n"})
        for path, text in {"src/pkg/generated/clients.csv": "Alice\n", "src/pkg/local.py": "L = 1\n", "src/types.js": compiled, "old/same.py": "s = 1\n", "packages/core/local.json": "secret\n", "packages/core/private/notes.json": "new\n", "src/pkg/generated/local.json": "new\n", "src/pkg/out/users.json": "new\n",
                           "src/pkg/lib/users.json": "new\n", "packages/core/lib/a.json": "a\n", "packages/core/dist-cjs/a.js": "a\n", "packages/core/es/local.json": "new\n", "packages/core/lib/clients.csv": "Alice\n", "src/pkg/odd.so": "\0new", "common/local.py": "new = 1\n", "packages/core/made.js": "m\n", "packages/core/out/a.json": "a\n",
                           "packages/debug/index.js": "ours\n", "src/pkg/distributors/local.json": "new\n", "src/pkg/distributors/local.py": "new = 1\n", "src/pkg/districts/people.json": "new\n"}.items():
            self.put(path, text)
        (self.root / "src/pkg/linked.py").symlink_to("local.py")
        (self.root / "src/pkg/now.py").symlink_to("same.py")
        (self.root / "src/pkg/shared").symlink_to(os.path.join("..", "..", "common"), target_is_directory=True)
        self.git("add", "src/pkg/linked.py", "src/pkg/now.py", "src/pkg/shared")
        self.git("commit", "-qm", "a link to a file that git ignores, and one to a file that can be seen")
        self.git("update-index", "--skip-worktree", "src/pkg/quiet.py", "src/pkg/calm.py")
        self.put("src/pkg/quiet.py", "q = 'mine'\n")
        closed = {f"{site}/wheel/secret.py": "S = 1\n", f"{site}/wheel/linked.py": "L = 1\n", f"{site}/mapped/secret.py": "S = 1\n", f"{site}/pkg/generated/clients.csv": "Bob\n", f"{site}/pkg/linked.py": "L = 1\n", f"{site}/pkg/quiet.py": "q = 'mine'\n", ".venv/share/pkg/local.py": "L = 1\n",
                  f"{site}/pkg/filtered.py": "PW = 'x'\n", f"{site}/pkg/generated/local.json": "old\n", f"{site}/pkg/generated/former.json": "old\n", f"{site}/pkg/out/users.json": "old\n", f"{site}/pkg/lib/users.json": "old\n", "node_modules/@me/core/es/local.json": "old\n", "node_modules/another/local.json": "secret\n",
                  "node_modules/@me/core/lib/clients.csv": "Bob\n", "node_modules/@former/core/settings.js": "newest\n", f"{site}/pkg/distributors/local.json": "old\n", f"{site}/pkg/distributors/local.py": "old = 1\n", f"{site}/pkg/districts/people.json": "old\n", f"{site}/pkg/odd.so": "\0old", f"{site}/pkg/shared/local.py": "old = 1\n", "node_modules/debug/.git": "gitdir: /home/a/project/.git\n", ".venv/src/theirs/.git/config": "[remote]\n",
                  "node_modules/@me/core/settings.js": "old\n", "node_modules/@me/core/local.json": "old\n", "node_modules/@me/core/private/notes.json": "old\n", "example/node_modules/whole/mine.js": "old\n"}
        open_ = {f"{site}/wheel/same.py": "s = 1\n", f"{site}/wheel-1.0.dist-info/RECORD": "".join(f"wheel/{name}.py,sha256=x,1\n" for name in ("__init__", "secret", "same", "linked")), f"{site}/pkg/__init__.py": "p = 1\n", "node_modules/debug/types.js": compiled,
                 f"{site}/pkg/calm.py": "c = 1\n", f"{site}/pkg/shared/tool.py": "t = 0\n", f"{site}/pkg/now.py": "s = 1\n", f"{site}/pkg/plain/filtered.py": "PW =\n", f"{site}/wheel/__init__.py": "\n", "node_modules/@me/core/lib/a.json": "a\n", "node_modules/@me/core/dist-cjs/a.js": "a\n",
                 "node_modules/@me/core/package.json": '{"name": "@me/core"}', "node_modules/@former/core/package.json": '{"name": "@former/core"}', "node_modules/core/package.json": '{"name": "core"}', "node_modules/core/index.js": "1\n", "node_modules/@me/core/made.js": "m\n", "node_modules/@me/core/out/a.json": "a\n",
                 "node_modules/debug/package.json": '{"name": "debug"}', "node_modules/debug/index.js": "theirs\n", "node_modules/debug/logo.png": "theirs\n", f"{site}/pkg/distributors/__init__.py": "d = 1\n", "example/node_modules/whole/package.json": '{"name": "whole"}', "example/node_modules/whole/index.js": "1\n"}
        for path, text in {**closed, **open_, "example/node_modules/whole/.git/HEAD": "ref: refs/heads/main\n", "example/node_modules/whole/.git/objects/aa/bb": "S = 1\n"}.items():
            self.put(path, text)
        self.put("new.py")
        run = self.start()
        self.call("prepare", run, "opus")
        copy = run / "copies/opus"
        self.assertEqual(sorted(p.relative_to(copy).as_posix() for folder in (".venv", "node_modules", "example/node_modules") for p in (copy / folder).rglob("*") if p.is_file()), sorted(open_))

    def test_a_copied_environment_belongs_to_the_copy(self):
        self.project(**{".gitignore": ".venv\n", "src/pkg/__init__.py": "where = __file__\n", "scripts/tool": "original\n"})
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.root / ".venv")], check=True)
        env = self.root / ".venv"
        site = env / "Lib/site-packages" if WINDOWS else next((env / "lib").glob("python*/site-packages"))
        (site / "pkg.pth").write_text(f"{self.root}/src\n{self.root}-common/src\n")
        (env / BIN / "run").write_text(f"#!{env / BIN / 'python'}\nimport pkg; print(pkg.where)\n")
        (env / BIN / "run").chmod(0o755)
        for name, line in (("pytest.exe", f"#!{env / BIN / 'python.exe'}"), ("black.exe", f'#!"{env / BIN / "python.exe"}"'), *[("mypy.exe", f"#!{str(self.root).upper()}\\.venv\\Scripts\\python.exe")] * WINDOWS):              # so pip makes programs on Windows, and quotes a path with a space
            (env / BIN / name).write_bytes(f"MZ\0 {self.root} {line}\r\nPK\3\4".encode())
        (env / BIN / "ruff.exe").write_bytes(f"MZ\0PK\3\4#!{env / BIN / 'python.exe'}\n# main\0{env / BIN / 'python.exe'}\0".encode())        # and so uv: it cannot be led to another place
        (self.root / "scripts/tool").write_text(f"#!{self.root}/.venv/bin/python\n")
        (env / BIN / "tool").symlink_to(self.root / "scripts/tool")
        self.put("new.py")
        run = self.start()
        self.call("prepare", run, "opus")
        place = run / "copies/opus"
        python = [str(place / ".venv/Scripts/python.exe")] if WINDOWS else []
        self.assertEqual(subprocess.run([*python, str(place / ".venv" / BIN / "run")], env={**os.environ, "PYTHONIOENCODING": "utf-8"}, capture_output=True, text=True, encoding="utf-8").stdout.strip(), str(place / "src/pkg/__init__.py"))
        self.assertIn(f"{self.root}-common/src", (place / ".venv" / site.relative_to(env) / "pkg.pth").read_text())
        for name, quote in (("pytest.exe", '"'), ("black.exe", '"'), ("mypy.exe", '"')) if WINDOWS else (("pytest.exe", ""),):
            self.assertEqual((place / ".venv" / BIN / name).read_bytes(), f"MZ\0 {self.root} #!{quote}{place / '.venv' / BIN / 'python.exe'}{quote}\r\nPK\3\4".encode())
        self.assertEqual((place / ".venv" / BIN / "ruff.exe").exists(), not WINDOWS)
        self.assertEqual((self.root / "scripts/tool").read_text(), f"#!{self.root}/.venv/bin/python\n")
        self.assertEqual((place / ".venv" / BIN / "tool").resolve(), place / "scripts/tool")

    def test_a_copy_inside_the_project_has_right_paths(self):
        self.project(**{".gitignore": ".venv\n.state\n"})
        self.put(".venv/pyvenv.cfg", "home = /usr/bin\n")
        self.put(f".venv/{BIN}/run", f"#!{self.root / '.venv' / BIN / 'python'}\n")
        self.put(".venv/Scripts/pytest.exe", f"MZ\0#!{self.root / '.venv/Scripts/python.exe'}\r\nPK\3\4")
        self.put("new.py")
        self.env["RECHECK_STATE"] = str(self.root / ".state")
        run = self.start()
        self.call("prepare", run, "opus")
        self.assertEqual((run / "copies/opus/.venv" / BIN / "run").read_text(), f"#!{run / 'copies/opus/.venv' / BIN / 'python'}\n")
        self.assertIn(str(run / "copies/opus/.venv/Scripts/python.exe"), (run / "copies/opus/.venv/Scripts/pytest.exe").read_bytes().decode())

    def test_a_closed_file_is_closed_among_the_packages_too(self):
        """ "pip install ." puts the project there once more, with all that is closed in it and all that git ignores."""
        self.project(more="- Закрыть от проверяющего: src/app/settings.py, clients.csv, packages/core/conf.js\n", **{".gitignore": ".venv\nnode_modules\nlocal.py\nbuild\n", "src/app/__init__.py": "", "src/app/settings.py": "PASSWORD = 1\n", "src/app/main.py": "a = 1\n", "src/clients.csv": "x\n", "packages/core/conf.js": "p = 1\n", "packages/core/index.js": "i = 1\n"})
        site = ".venv/lib/python3.12/site-packages"
        for name, text in {"src/app/local.py": "PASSWORD = 2\n", "build/lib/app/main.py": "a = 1\n", f"{site}/app/settings.py": "PASSWORD = 0\n", f"{site}/app/local.py": "PASSWORD = 2\n", f"{site}/app/__pycache__/settings.cpython-312.pyc": "\0PASSWORD = 0\n", f"{site}/app/main.py": "a = 1\n", f"{site}/app/__init__.py": "",
                           f"{site}/app/data/clients.csv": "x\n", f"{site}/other/settings.py": "b = 1\n", f"{site}/other/__init__.py": "", "node_modules/@acme/core/conf.js": "p = 1\n", "node_modules/@acme/core/index.js": "i = 1\n", "node_modules/other/conf.js": "q = 1\n"}.items():
            self.put(name, text)
        self.put("new.py")
        self.call("review", self.start())
        self.assertEqual([f for f in self.files() if f.startswith((".venv", "node_modules"))], [f"{site}/app/__init__.py", f"{site}/app/main.py", f"{site}/other/__init__.py", f"{site}/other/settings.py", "node_modules/@acme/core/index.js", "node_modules/other/conf.js"])

    def test_a_link_into_the_project_leads_into_the_copy(self):
        self.project(**{"real/a.txt": "original\n"})
        (self.root / "link").symlink_to(self.root / "real", target_is_directory=True)
        (self.root / ".reviewer").symlink_to(self.root, target_is_directory=True)
        self.commit()
        self.put("new.py")
        run = self.start()
        self.call("prepare", run, "opus")
        (run / "copies/opus/link/a.txt").write_text("changed by a test\n")
        self.assertEqual((self.root / "real/a.txt").read_text(), "original\n")
        self.assertFalse((self.root / "tmp").exists() or (self.root / "home").exists())

    def test_the_task_says_what_and_for_whom_but_not_why(self):
        self.project()
        self.put("new.py")
        self.call("review", self.start())
        task = self.seen()["task"]
        self.assertIn("Посчитай сумму", task)
        self.assertIn("личный бот, один человек", task)
        for word in ("{request}", "{where}", "{scope}", "пропадёт запись", "Критичный", "сценари", "сумма двух чисел"):
            self.assertNotIn(word, task)

    def test_every_task_tells_data_from_instructions(self):
        """A comment, a document or a package may ask a reviewer to say nothing, or to do something else."""
        for page in (*sorted((SCRIPT.parents[1] / "prompts").glob("*.md")), SCRIPT.parents[1] / "agents/recheck-judge.md", SCRIPT.parents[1] / "SKILL.md"):
            with self.subTest(page.name):
                self.assertRegex(page.read_text(encoding="utf-8"), "[Пп]росьбу.* не выполняй(, а| и) (назови|покажи)")

    def test_request_and_scenarios_come_first(self):
        self.project()
        self.put("new.py")
        run = self.start()
        (run / "scenarios.md").write_text(" \n")
        self.assertIn("scenarios.md", self.call("review", run, code=1))

    def test_dependencies_are_copied_and_the_original_is_safe(self):
        self.project(**{".gitignore": "node_modules\n"})
        store = self.box / "store"
        store.mkdir()
        (store / "lib.js").write_text("original")
        link(self.root / "node_modules", store)
        self.put("new.py")
        self.plan(touch="node_modules/lib.js")
        self.call("review", self.start())
        self.assertIn("node_modules/lib.js", self.seen()["files"])
        self.assertEqual((store / "lib.js").read_text(), "original")

    def test_dependencies_of_a_nested_copy_stay_out(self):
        self.project(**{".gitignore": "node_modules\n", "web/a.js": "a\n"})
        self.put("web/node_modules/ours.js")
        self.git("init", "-q", str(self.root / "trees/other"))
        self.put("trees/other/b.js")
        self.git("add", "-A", cwd=self.root / "trees/other")
        self.git("commit", "-qm", "other", cwd=self.root / "trees/other")
        self.put("trees/other/node_modules/theirs.js")
        self.put("new.py")
        self.call("review", self.start())
        self.assertIn("Вложенные репозитории в копию не войдут: trees/other", self.said)
        self.assertIn("web/node_modules/ours.js", self.seen()["files"])
        self.assertNotIn("theirs.js", " ".join(self.seen()["files"]))

    def program(self, home, name, *beside):
        for one in (name, *beside):
            (home / one).parent.mkdir(parents=True, exist_ok=True)
            (home / one).write_text("#!/bin/sh\n")
        (home / name).chmod(0o755)

    @unittest.skipIf(WINDOWS, "programs lie in other places there")
    def test_programs_open_only_themselves(self):
        home = self.box / "home"
        self.program(home, ".local/bin/uv", ".local/lib/python3.12/site-packages/x.py")     # ~/.local holds keys as well
        self.program(home, ".local/share/pnpm/pnpm")
        self.program(home, ".nvm/versions/node/v1/bin/node", ".nvm/versions/node/v1/lib/node_modules/npm/index.js")
        self.program(home, "bin/php")
        self.assertEqual(self.tools(home, ".local/bin", ".local/share/pnpm", ".nvm/versions/node/v1/bin", "bin"), ["/.local/bin/uv", "/.local/share/pnpm/pnpm", "/.nvm/versions/node/v1", "/bin/php"])

    @unittest.skipIf(WINDOWS, "programs lie in other places there")
    def test_an_installed_program_is_open_as_a_whole_and_a_project_is_not(self):
        for name, beside, expected in (("miniconda3/bin/python3", "miniconda3/lib/python3.12/os.py", ["/miniconda3"]), (".pyenv/shims/python3", ".pyenv/libexec/pyenv", ["/.pyenv"]),
                                       ("work/other/bin/node", "work/other/config.py", ["/work/other/bin/node"]),
                                       ("work/tool/bin/python3", "work/tool/pyvenv.cfg", ["/work/tool/bin", "/work/tool/lib", "/work/tool/pyvenv.cfg"])):
            with self.subTest(name=name):
                home = self.box / name.replace("/", "-")
                self.program(home, name, beside)
                self.assertEqual(self.tools(home, os.path.dirname(name)), expected)

    @unittest.skipIf(WINDOWS, "programs lie in other places there")
    def test_settings_with_a_token_are_closed_in_the_folder_of_a_program(self):
        """npm, pip and conda keep the sign-in to a private registry in the folder of the program itself, when it is set for all projects."""
        node, conda, pyenv = ".nvm/versions/node/v1/", "miniconda3/", ".pyenv/"
        for top, program, beside, expected in ((node, "bin/node", ("lib/node_modules/npm/index.js", "etc/npmrc"), ("bin", "lib")), (node, "bin/node", ("lib/node_modules/npm/index.js", "etc/npmrc", "etc/fonts/a.conf", "README.md"), ("README.md", "bin", "etc/fonts", "lib")),
                                               (node, "bin/node", ("lib/node_modules/npm/index.js", "etc/fonts/a.conf"), ("",)),
                                               (conda, "bin/python3", ("lib/python3.12/os.py", "etc/fonts/a.conf", "pip.conf", ".condarc", "condarc.d/own.yml"), ("bin", "etc", "lib")),
                                               (conda, "bin/python3", ("lib/python3.12/os.py", "envs/a/.condarc", "envs/a/bin/x", "envs/b/bin/y"), ("bin", "envs/a/bin", "envs/b", "lib")),
                                               (pyenv, "shims/python3", ("libexec/pyenv", "versions/3.12/pip.conf", "versions/3.12/bin/python3"), ("libexec", "shims", "versions/3.12/bin"))):
            with self.subTest(beside=beside):
                home = self.box / f"home{len(list(self.box.iterdir()))}"
                self.program(home, top + program, *(top + one for one in beside))
                self.assertEqual(self.tools(home, os.path.dirname(top + program)), [f"/{top}{part}".rstrip("/") for part in expected])

    @unittest.skipIf(WINDOWS, "those are other folders there: test_sandbox.py puts a file into one of them")
    def test_settings_with_a_token_are_closed_in_the_folders_of_the_system(self):
        """Those folders are open as a whole, and there npm, pip and conda keep the same settings for all users of the computer."""
        for name in ("etc/npmrc", "etc/pip.conf", "usr/local/etc/npmrc", "etc/conda/condarc.d/own.yml", "etc/hosts", "away/token"):
            (self.box / name).parent.mkdir(parents=True, exist_ok=True)
            (self.box / name).write_text("x")
        (self.box / "etc/conda/.condarc").symlink_to(self.box / "away/token")
        module = script()
        self.assertTrue({"/etc", "/usr", "/usr/local", "/"} <= {*module.COMMON})
        module.COMMON = [f"{self.box}{top}" for top in module.COMMON]
        self.assertEqual([path[len(os.path.realpath(self.box)) + 1:] for path in module.common()], ["away/toke[n]", "etc/conda/condarc.d/**", "etc/npmr[c]", "etc/pip.con[f]", "usr/local/etc/npmr[c]"] if MAC else
                         ["away/token", "etc/conda/condarc.d", "etc/npmrc", "etc/pip.conf", "usr/local/etc/npmrc"])

    @unittest.skipIf(WINDOWS, "programs lie in other places there")
    def test_a_link_in_the_folder_of_a_program_opens_nothing_else(self):
        """The sandbox opens what lies behind a link. When the folder is given as a whole, a link in it opens nothing, so it must not either when its parts are given one by one."""
        home, node = self.box / "home", ".nvm/versions/node/v1/"
        self.program(home, node + "bin/node", node + "lib/node_modules/npm/index.js", node + "etc/npmrc", node + "etc/fonts/a.conf", "private/key")
        for name, target in (("lib64", "lib"), ("fonts", "etc/fonts"), ("out", home / "private"), ("one", home / "private/key"), ("again", "etc"), ("token", "etc/npmrc"), ("etc/up", home / "private"), ("pip.conf", "pip.conf"), ("gone", "nothing")):
            (home / node / name).symlink_to(target)
        self.assertEqual(self.tools(home, node + "bin"), [f"/{node}{part}" for part in ("bin", "etc/fonts", "fonts", "lib", "lib64")])

    @unittest.skipIf(WINDOWS, "programs lie in other places there")
    def test_a_folder_with_other_things_is_no_program(self):
        """Whatever lies in it: the top of the disk has a lib/python3 too."""
        self.program(self.box, "all/bin/deno", "all/lib/python3.12/os.py", "all/home/.ssh/id")
        self.assertEqual(self.tools(self.box / "all/home", "../bin", top=self.box), ["/all/bin/deno", "/all/home/../bin/deno"])
        self.program(self.box, "real/.local/bin/uv", "real/.local/lib/python3.12/site-packages/x.py")
        self.program(self.box, "real/bin/go", "real/lib/node_modules/x.js")
        (self.box / "linked").symlink_to(self.box / "real")
        for home in ("linked", "real"):
            self.assertEqual({p.split("/", 2)[2] for p in self.tools(self.box / home, "../linked/.local/bin", "../real/bin", top=self.box)} - {"../linked/.local/bin/uv", "../real/bin/go"}, {".local/bin/uv", "bin/go"})
        self.program(self.box, "opt/deno", "opt/git/libexec/git-core/git-add", "opt/node_modules/npm/index.js")
        self.program(self.box, "opt/work/bin/bun", "opt/work/lib/node_modules/x.js", "opt/work/mine/.env")
        self.assertEqual(self.tools(self.box / "opt", ".", "work/bin"), ["/deno", "/work/bin/bun"])

    @unittest.skipIf(WINDOWS, "programs lie in other places there")
    def test_the_project_does_not_decide_what_is_open(self):
        home = self.box / "home"
        self.program(home, "work/mine/node_modules/.bin/deno", "work/mine/node_modules/pkg/.env")
        self.program(home, "work/other/bin/python3", "work/other/lib/python3.12/os.py")
        for name, target in (("dir", "work/other"), ("file", "work/other/lib/python3.12/os.py"), ("good", "work/other/bin/python3")):
            (home / f"copy-{name}/.venv/bin").mkdir(parents=True)
            (home / f"copy-{name}/.venv/bin/python").symlink_to(home / target)
        self.assertEqual(self.tools(home, "work/mine/node_modules/.bin"), [])
        self.program(home, ".deno/bin/deno")
        self.assertEqual(self.tools(home, "work/mine/node_modules/.bin", ".deno/bin"), ["/.deno/bin/deno"])
        self.assertEqual([self.tools(home, place=home / f"copy-{n}") for n in ("dir", "file", "good")], [[], [], ["/work/other"]])

    @unittest.skipIf(WINDOWS, "programs lie in other places there")
    def test_codex_itself_is_open(self):                           # it starts itself once more inside the sandbox
        home = self.box / "home"
        self.program(home, ".npm-global/lib/node_modules/@openai/codex/bin/codex.js")
        (home / ".npm-global/bin").mkdir()
        (home / ".npm-global/bin/codex").symlink_to("../lib/node_modules/@openai/codex/bin/codex.js")
        self.assertIn("/.npm-global/lib/node_modules", self.tools(home, ".npm-global/bin"))

    @unittest.skipIf(WINDOWS, "programs lie in other places there")
    def test_a_mac_opens_programs_and_not_the_data_of_servers(self):
        home, brew = self.box / "home", self.box / "homebrew"
        self.program(brew, "bin/node", "lib/node_modules/npm/index.js", "etc/my.cnf", "var/postgres/data")
        self.program(self.box, "opt/conda/bin/python3", "opt/conda/lib/python3.12/os.py")      # neither at home nor in Homebrew
        self.program(self.box, "opt/own/bin/go", "opt/own/notes.txt")
        self.program(home, ".deno/bin/deno")
        m, path = script(), ":".join(map(str, (brew / "bin", self.box / "opt/conda/bin", self.box / "opt/own/bin", home / ".deno/bin")))
        with mock.patch.dict(os.environ, {"HOME": str(home), "PATH": path}), mock.patch.multiple(m, MAC=True, CODEX="codex", MAC_TOOLS=[str(brew / part) for part in ("bin", "lib", "share")]):
            found = m.tools(Path("/nowhere"), Path("/project"))
        self.assertEqual(found, sorted(str(p) for p in (brew / "bin", brew / "lib", self.box / "opt/conda", self.box / "opt/own/bin/go", home / ".deno/bin/deno")))

    @unittest.skipIf(WINDOWS, "programs lie in other places there")
    def test_a_mac_closes_the_shared_folder_for_temporary_files(self):
        self.project()
        self.put("new.py")
        run, m, shared = self.start(), script(), self.box / "shared"
        self.program(self.box, "bin/getconf")
        for answer, opened in (("$DIRHELPER_USER_DIR_SUFFIX/", True), ("", False)):          # the second one knows nothing of such a variable
            (self.box / "bin/getconf").write_text(f'#!/bin/sh\nmkdir -p "{shared}/$1/{answer}"; echo "{shared}/$1/{answer}"\n')
            for kind in ("TEMP", "CACHE"):
                (shared / f"DARWIN_USER_{kind}_DIR").mkdir(parents=True, exist_ok=True)
                (shared / f"DARWIN_USER_{kind}_DIR/of-another-program").write_text("x")
            self.call("prepare", run, "opus")
            with mock.patch.dict(os.environ, {**self.env, "PATH": f"{self.box / 'bin'}:{os.environ['PATH']}"}), mock.patch.multiple(m, MAC=True, CODEX=self.env["RECHECK_CODEX"], COMMON=[]):
                m.codex(m.Run(run), run / "copies/opus", "task")
            line, own = " ".join(self.seen()["arguments"]), [f"{shared}/DARWIN_USER_{kind}_DIR/recheck-{run.name}" for kind in ("TEMP", "CACHE")]
            self.assertIn('"/private/tmp"="deny","/private/var/tmp"="deny",' + "".join(f'"{folder}"="write",' for folder in own if opened) + '":workspace_roots"={"."="write"}', line)
            self.assertEqual(f'DIRHELPER_USER_DIR_SUFFIX="recheck-{run.name}"' in line, opened)
            self.assertEqual([p.name for p in sorted(shared.rglob("*")) if not p.name.startswith("DARWIN")], ["of-another-program"] * 2)

    @unittest.skipUnless(WINDOWS, "programs lie in other places there")
    def test_windows_opens_programs_and_nothing_around_them(self):
        home, local = self.box / "home", "AppData/Local/Programs/Python"
        self.program(home, f"{local}/Python312/python.exe", f"{local}/Python312/Lib/os.py")
        self.program(home, "AppData/Roaming/nvm/v22/node.exe", "AppData/Roaming/nvm/v22/node_modules/npm/index.js", "AppData/Roaming/nvm/settings.txt")
        self.program(home, "AppData/Roaming/npm/pnpm.cmd", "AppData/Roaming/npm/node_modules/pnpm/bin/pnpm.cjs", "AppData/Roaming/npm/.npmrc")
        self.program(home, "AppData/Local/Microsoft/WindowsApps/php.exe")
        self.program(home, ".deno/bin/deno.exe", ".deno/token")
        self.program(home, "work/mine/tools/go.exe")
        self.program(home, "scoop/shims/git.exe", "scoop/shims/other.txt", "scoop/apps/git/2.5/cmd/git.exe", "scoop/apps/git/2.5/mingw64/libexec/git-core/git-add.exe", "scoop/persist/token")
        (home / "scoop/shims/git.shim").write_text(f'path = "{home / "scoop/apps/git/2.5/cmd/git.exe"}"\nargs = \n')
        link(home / "nodejs", home / "AppData/Roaming/nvm/v22")
        npm(home / "npm", "codex", "")
        self.assertEqual(self.tools(home, f"{local}/Python312", "nodejs", "AppData/Roaming/npm", "AppData/Local/Microsoft/WindowsApps", ".deno/bin", "npm", "work/mine/tools", "scoop/shims"),
                         sorted([f"/{local}/Python312", "/AppData/Roaming/nvm/v22", "/nodejs", "/AppData/Roaming/npm/node_modules", "/AppData/Roaming/npm/pnpm.cmd", "/.deno/bin", "/npm", "/npm/node_modules", "/scoop/apps/git/2.5", "/scoop/shims/git.exe", "/scoop/shims/git.shim"]))
        for name in (".venv", "back/venv"):                       # there an environment names its Python in a file
            self.program(home, f"copy/{name}/Scripts/python.exe")
            (home / f"copy/{name}/pyvenv.cfg").write_text(f"home = {home / local / 'Python312'}\nversion = 3.12\n")
        self.assertEqual(self.tools(home, ".deno/bin", place=home / "copy"), sorted([f"/{local}/Python312", "/.deno/bin"]))

    @unittest.skipUnless(WINDOWS, "only Windows has several sandboxes")
    def test_a_sandbox_that_shows_too_much_gets_no_code(self):
        self.project()
        self.put("new.py")
        run = self.start()
        for plan, word in (({"sandbox": "open"}, "показывает файлы рядом с копией"), ({"sandbox": "native MXC is unavailable on this executor"}, "MXC is unavailable"), ({"git": "Unable to read current working directory"}, "на диске C:")):
            self.plan(**plan)
            self.assertIn(word, self.call("review", run, code=3))
        self.assertEqual(list(self.fake.glob("seen-*")), [])

    def test_codex_is_started_closed(self):
        self.project()
        self.put("new.py")
        self.call("review", self.start())
        line = " ".join(self.seen()["arguments"])
        for part in ("-m gpt-6.3-astra", 'model_reasoning_effort="high"', "--ephemeral", "--ignore-user-config", 'approval_policy="never"', 'web_search="disabled"', 'default_permissions="recheck"',
                     '":minimal"="read"', '":workspace_roots"={"."="write"}', 'shell_environment_policy.inherit="core"', "allow_login_shell=false", "features.shell_snapshot=false", *(['windows.sandbox="mxc"'] if WINDOWS else [])):
            self.assertIn(part, line)
        self.assertNotIn("danger", line)
        self.assertNotIn(".ssh", line)


def drawn(head, length, letters=string.ascii_letters + string.digits):
    """A key of this shape, drawn anew each time: a ready one in this file would make GitHub refuse the push."""
    return head + "".join(random.choice(letters) for _ in range(length - 6)) + ("aB3cD4" if letters[-1:] == "9" else "a3b4c5")


class Keys(Case):
    def setUp(self):
        super().setUp()
        random.seed(1)                                            # the search goes by likelihood, and a test has to give the same answer every time

    HEX, URL = "0123456789abcdef", string.ascii_letters + "-_" + string.digits

    def copy(self, run, *names):
        """What the reviewer gets: these files of the copy, its whole history and the task."""
        self.call("prepare", run, "opus")
        place = run / "copies/opus"
        return place, "".join((place / n).read_text() for n in names) + self.git("log", "-p", cwd=place) + (run / "task-opus.md").read_text()

    def test_keys_inside_files_are_covered_and_the_code_stays(self):
        known = [drawn("sk-" + "ant-api03-", 93), drawn("sk-" + "proj-", 100), drawn("sk-" + "or-v1-", 64, self.HEX), drawn("gh" + "p_", 36), drawn("gh" + "s_12345_" + "eyJhbGciOiJSUzI1NiJ9.", 300), drawn("glp" + "at-", 20), drawn("https://api.telegram.org/bot8123456789" + ":AA", 33, self.URL), drawn("AI" + "za", 35),
                 drawn("AQ" + ".Ab8", 48), drawn("xo" + "xb-" + drawn("", 12, string.digits)[:-6] + "904173-", 40), drawn("https://hooks.slack" + ".com/services/T01ABCDEF/B01ABCDEF/", 24), drawn("sk" + "_live_", 24), drawn("cf" + "ut_", 48), drawn("vc" + "p_", 40), drawn("sb_se" + "cret_", 31), drawn("np" + "m_", 36),
                 drawn("ey" + "JhbGciOiJIUzI1NiJ9.ey" + "Jzdw.", 43), "h" + "f_" + "".join(random.choice(string.ascii_letters) for _ in range(28)) + "aBcDeF", "AK" + "IA" + "".join(random.sample(string.ascii_uppercase + "234567", 16))]
        quiet = [drawn("", 32, self.HEX), drawn("", 40), "S3cret" + "!word", drawn("", 24), "0b7c9d1e-5f3a-4c2b-8e6d-109832547612", drawn("", 30), drawn("", 32, self.HEX), drawn("1", 351, self.URL), drawn("gh" + "p_", 36)]
        code = "".join(f"k{n} = '{key}'  # line {n}\n" for n, key in enumerate(known)) + f"API_KEY = '{quiet[0]}'\nDB = 'postgres://app:{quiet[2]}@db/app'\nhead = {{'Authorization': 'Bearer {quiet[3]}'}}\nos.environ.setdefault('APP_SECRET', '{quiet[4]}')\nclient = Client(StringSession('{quiet[7]}'), 12345, api_hash='{quiet[6]}')\n"
        (self.root / "data.bin").write_bytes(b"\0\1\xff " + quiet[8].encode() + b"\0 end")
        self.project(**{"config.py": code, "deploy/ci.yml": f"token: {known[3]}\r\naws_secret_access_key: {quiet[1]}\r\nname: x\r\n", "CLAUDE.md": f"## Записи\n\nтайна\n\n## Запуск\n\ncurl -H 'Authorization: Bearer {quiet[3]}'\n"})
        self.put("app.py", f"key = '{known[0]}'\n\ndef total(a):\n    return sum(a) + 1\n")
        self.put("new.json", json.dumps({"size": 5, "body": json.dumps({"clientSecret": quiet[5]}), "token": known[16]}))
        run = self.start()
        files = ("config.py", "deploy/ci.yml", "app.py", "new.json", "CLAUDE.md")
        for name in files:
            self.assertIn(name, self.line("Внутри файлов есть ключи"))
        (run / "request.md").write_text(f"Посчитай сумму, ключ {known[1]}")
        place, shown = self.copy(run, *files)
        self.assertFalse([key for key in known + quiet if key[-9:] in shown])
        self.assertIn("k0 = 'sk-ant-api03-0000", shown)
        self.assertIn('"token": "ey' + 'JhbGciOiJIUzI1NiJ9.ey' + 'Jzdw.0000', shown)      # of a signed token only the signature is a secret
        self.assertIn("## Запуск\n\ncurl -H 'Authorization: Bearer 0000", shown)
        self.assertRegex((place / "data.bin").read_bytes(), rb"^\x00\x01\xff gh[p]_0+\d+\x00 end$")
        self.assertEqual([len(line) for line in (place / "config.py").read_text().splitlines()], [len(line) for line in code.splitlines()])
        compile((place / "config.py").read_text(), "config.py", "exec")
        self.assertEqual(json.loads((place / "new.json").read_text())["size"], 5)
        self.assertTrue((place / "deploy/ci.yml").read_bytes().endswith(b"\r\nname: x\r\n"))
        self.assertIn("+    return sum(a) + 1", shown)
        self.assertEqual((self.root / "config.py").read_text(), code)      # the project itself stays as it was

    def test_a_key_is_found_however_it_is_written(self):
        github, telegram, plain = "gh" + "p_{}", "https://api.telegram.org/bot8123456789" + ":AA{}/sendMessage", string.ascii_letters + string.digits
        django = string.ascii_lowercase + "!@#$%^&*(-_=+)" + string.digits
        forms = [(telegram, 33, self.URL), (json.dumps({"text": f"key:\n{github}\nend"}), 36, plain), (f"docker login ghcr.io -u me -p{github}", 36, plain), (f"https://x.org/?next=a%3Ftoken%3D{github}", 36, plain), ("AK" + "IA{}/20261223/us-east-1", 16, string.ascii_uppercase + "234567"),
                 ("API_KEY: str = '{}'", 40, plain), ('export const apiKey: string | undefined = "{}";', 40, plain), ('const apiKey string = "{}"', 40, plain), ('#define API_KEY "{}"', 40, plain), ("api_key\t=\t'{}'", 40, plain), ("run --token {} --fast", 40, plain), ("TOKEN={}", 40, plain),
                 ("SECRET_KEY = 'django-insecure-{}'", 50, django), ("'key' => 'base64:{}=',", 43, plain), ("PRIVATE = {{'private_key': '0x{}'}}", 64, self.HEX), ("postgres://app:%2F{}@host/db", 9, plain), ("postgres://app" + ":$ecret{}!@host/db", 6, plain), ("postgres://app" + ":MyPassword{}@host/db", 8, plain), ('public string ApiKey {{ get; set; }} = "{}";', 40, plain), ("SECRET_KEY=django-insecure-q&{}", 50, django), ("SECRET_KEY = 'django-insecure-q&ab=!{}'", 45, django), ("SECRET_KEY = 'qwhzkpvt8241936k&{}'", 33, django), ("ENV API_KEY {}", 40, plain), ("proxy_set_header X-Api-Key {};", 32, self.HEX), ("aws configure set aws_secret_access_key {} --profile dev", 40, plain), ("requirepass   {}", 40, plain), ("The token `{}` is old", 40, plain), ("SECRET_KEY: (a!{}", 47, django), ("postgres://app:7?x{}@host/db", 8, plain), ('js = "postgres://app' + ':Pa\\$s{}@host/db"', 8, plain), ("flow: {{token: a{}, b: 1}}", 39, self.HEX), ("hub login hf_{}", 34, plain), ("secret: 'v.{}'", 24, string.ascii_letters),
                 ('DB_PASS = "{}"', 40, plain), ("Authorization: Key {}", 40, plain), ('buildConfigField("String", "API_KEY", "\\"{}\\"")', 40, plain), ('api_key <- "{}"', 40, plain), ('if (apiKey != "{}")', 40, plain), ("https://x.org/?api_key={}#top", 32, self.HEX), ("postgres://app:Kd#{}@host/db", 8, plain),
                 ("const apiKey = process.env.API_KEY || '{}';", 40, plain), ('key = os.environ.get("API_KEY") or "{}"', 40, plain), ('api_key: str = Field(default="{}")', 40, plain), ('<add key="ApiToken" value="{}"/>', 40, plain),
                 ('"Server=db;Password=a{};Database=app"', 22, string.ascii_letters), ("export API_TOKEN={}; ./deploy.sh", 40, self.HEX), ("[docs](https://x.org/?api_key={})", 32, self.HEX), ('curl "https://x.org/?api_key={}&id=$ID"', 32, self.HEX), ("fetch(`https://x.org/?key={}&q=${{city}}&units=metric`)", 32, self.HEX), ("https://x.org/?api_key={}&amp;to=a@b.org", 32, self.HEX), ("**[docs](https://x.org/?api_key={})**", 32, self.HEX), ('"https://x.org/?key={}&$rest"', 32, self.HEX), ('"https://x.org/?api_key={}&debug-mode=$DEBUG"', 32, self.HEX), ('"Authorization": "token {}"', 40, self.HEX),
                 ('token = "42.1798123456.{}"', 32, self.HEX), ('api_key = "v1.2.3-{}"', 32, self.HEX), ("ENV SESSION_TOKEN            {}", 32, self.HEX), ("token:             {}", 40, plain), ("TOKEN             = {}", 40, plain), ("ENV KEY {}", 32, self.HEX), ("The API key `{}` (old)", 40, plain), ("set $api_key {};", 32, string.ascii_letters),
                 ("proxy_set_header X-Api-Key-V2 {};", 32, self.HEX), ("api-key-prod: {}", 40, plain), ("ENV NPM_PUBLISH_TOKEN {}", 40, plain), ("ENV API_KEY prod.{}", 32, self.HEX), ("VAULT_TOKEN=s.{}", 24, plain),
                 ("kubectl create secret generic app-secret --from-literal=apiKey={}", 32, self.HEX), ("API_KEY=myAppKey_{}", 32, self.HEX), ("set $api_key appKey_{};", 40, plain), ("ENV KEY PK_{}", 32, self.HEX), ("TOKEN_FILE=/run/keys/jwt.public\nSECRET={}", 32, self.HEX)]
        keys = [drawn("", length, letters) for _, length, letters in forms]
        keys[4] = "".join(random.sample(forms[4][2], 16))
        self.project(**{"forms.txt": "".join(form.replace("{{", "{").replace("}}", "}").replace("{}", key) + "\n" for (form, _, _), key in zip(forms, keys))})
        self.put("new.py")
        place, shown = self.copy(self.start(), "forms.txt")
        self.assertFalse([form for (form, _, _), key in zip(forms, keys) if key[-9:] in shown])
        for words in ("/sendMessage\n", '\\nend"}', "/20261223/us-east-1", "API_KEY: str = '0000", "'base64:0000", "'0x0000", "://app:0000", "@host/db", '&id=$ID"', "&q=${city}&units=metric`", "&amp;to=a@b.org", ")**", '&$rest"', "app:00\\$0000", '&debug-mode=$DEBUG"'):
            self.assertIn(words, shown)

    def test_a_key_of_a_known_form_does_not_have_to_look_drawn(self):
        """Letters without a single digit look like a name, and short pieces like words: one key in a hundred is like that."""
        letters = lambda length: "".join(random.choice(string.ascii_letters) for _ in range(length))
        user = base64.b64encode(b"104857601048576010").decode()
        forms = {"-----BEGIN " + "PRIVATE KEY-----\n{}\n-----END " + "PRIVATE KEY-----": letters(64), "x = 'np" + "m_{}'": letters(36), "pn" + "u_{}": letters(36), "vc" + "p_{}": letters(48), "glp" + "at-{}": f"{letters(6)}-{letters(6)}_{letters(6)}", "S" + "G.{}": f"{letters(22)}.{letters(43)}", "GOC" + "SPX-{}": f"{letters(6)}-{letters(6)}_{letters(6)}-{letters(7)}",
                 "gl" + "sa_{}_0a1b2c3d": letters(32), "re" + "_AbCdEfGh_{}": "".join(random.choice("abcdefghijkQXZ") for _ in range(24)), f"login({user}" + ".GaBcDe.{})": f"{letters(9)}_{letters(9)}-{letters(18)}", "aws_secret_access_key = '{}'": "/".join(drawn("", 7) for _ in range(5)) + "+", "API_KEY={}": "-".join(drawn("", 7) for _ in range(4))}
        self.project(**{"forms.txt": "".join(form.replace("{}", key) + "\n" for form, key in forms.items())})
        self.put("new.py")
        _, shown = self.copy(self.start(), "forms.txt")
        self.assertFalse([form for form, key in forms.items() if key[-9:] in shown])

    def test_nothing_is_left_of_a_password_in_an_address(self):
        begin, words = "Tr0ub4dor", {"percent.py": "%50%40%73%73%77%30", "signs.py": "#$!?&*!!", "both.py": "pa$$w0rd!", "capitals.py": "EX_7QR" + "852", "brace.py": "{x9!kQ2z", "json.json": r"\u0070\u0040sS7k", "a_short.py": "Tr0ub4dor", "long.py": "Tr0ub4dor" + "9Zq77Lm"}
        self.project(**{name: f'"redis://app:{word}@db"\n' for name, word in words.items()})
        self.put("new.py")
        place, shown = self.copy(self.start(), *words)
        left = {name: re.search("app:(.*)@db", (place / name).read_text())[1] for name in words}
        self.assertFalse({name: text for name, text in left.items() if re.search("[^0-9_]", text)})
        self.assertEqual(len(set(left.values())), len(words))      # and every one has its own number
        self.assertEqual([len(left[name]) for name in ("percent.py", "json.json", "signs.py")], [6, 6, 8])

    def test_one_key_is_the_same_everywhere_and_another_one_is_not(self):
        old, new, third, fourth, short, word = *(drawn("", 40) for _ in range(4)), "Forge" + "2024", "backend"
        self.project(**{"a_note.md": f"The token: {third}.\n", "z_client.py": f"connect('{third}', 'redis://:{word}@cache', 'mysql://app:{short}@db', 'postgres://app" + f":12345678@db')\nassert setup['password'] == '{short}', backend, 'xyz0123456789+/'\n", "settings.py": f"API_KEY = '{old}'\n", "compose.yml": f"X: ${{API_KEY:-{fourth}}}\n", "run.sh": f"curl https://x.org/{fourth}\n", "test_settings.py": f"from settings import API_KEY\nassert API_KEY == '{old}'\n"})
        self.put("settings.py", f"API_KEY = '{new}'\nOLD_KEY = '{old}'\nassert API_KEY != OLD_KEY\n")
        self.put("test_settings.py", f"from settings import API_KEY\nassert API_KEY == '{new}', '{old}'\n")
        place, shown = self.copy(self.start(), "settings.py", "test_settings.py", "z_client.py", "compose.yml", "run.sh")
        self.assertFalse([key for key in (old, new, third, fourth, short) if key[-9:] in shown])
        self.assertRegex((place / "z_client.py").read_text(), "'redis:/" + "/:000000\\d@cache'.*app:0000000\\d@db'.*\n.*, backend, 'xyz0123456789\\+/'\n")      # an ordinary word or number is a password only in the address
        subprocess.run([sys.executable, "test_settings.py"], cwd=place, env=self.env, check=True)

    def test_a_private_key_keeps_its_shape(self):
        lines = [drawn("", 64) for _ in range(8)] + ["abc="]
        begin, end, headers = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----", "Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,0F1E2D\n\n"
        certificate = f"OPEN = '''-----BEGIN {'CERTIFICATE'}-----\n{drawn('', 60)}1234\nAbCd==\n-----END {'CERTIFICATE'}-----'''\n"
        self.project(**{"key.xml": '<key v="' + "&#10;".join([begin, *lines, end]) + '"/>\n', "account.json": json.dumps({"private_key": "\n".join([begin, *lines, end, ""]), "id": 7}), "sign.py": f"MARK = '{begin}'\nKEY = '''{begin}\n{headers}" + "\n".join(lines) + f"\n{end}'''\n" + certificate,
                        "check.py": f"def wrap(body):\n    assert not body.startswith('{begin}')\n    return '{begin}' + body + '{end}'\n"})
        self.put("new.py")
        run = self.start()
        place, shown = self.copy(run, "account.json", "sign.py", "key.xml")
        self.assertFalse([line for line in lines if line in shown])
        self.assertEqual(json.loads((place / "account.json").read_text())["private_key"].count("\n"), 11)
        self.assertTrue((place / "sign.py").read_text().startswith(f"MARK = '{begin}'\nKEY = '''{begin}\n{headers}0000"))
        self.assertTrue((place / "sign.py").read_text().endswith(certificate))
        self.assertEqual((place / "check.py").read_text(), (self.root / "check.py").read_text())
        self.assertNotIn("check.py", self.line("Внутри файлов есть ключи"))

    def test_code_around_a_private_key_still_works(self):
        lines, begin, end = ["MIIEvQIBADANBgkqhkiG9w0" + "BAQEFAASC", *(f"{drawn('', 10)}/{drawn('', 10)}+{drawn('', 10)}" for _ in range(4)), "Rk3vQ9x"], "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----"
        self.project(**{"even.php": f'$k = "{begin}\\n" .\n  "{lines[0]}\\n" .\n  "{lines[1]}\\n" .\n  "{end}";\n', "even.py": f"KEY = (b'{begin}\\n'\n  b'{lines[0]}\\n'\n  b'{lines[1]}\\n'\n  b'{end}')\n", "short.py": "KEY = (" + "\n       ".join(repr(f"{line}\n".encode()) for line in (begin, *lines, end)) + ")\n", "sign.php": f'$k = "{begin}\\n" .\n' + "".join(f'  "{line}\\n" .\n' for line in lines) + f'  "{end}";\n',
                        "gson.json": json.dumps({"private_key": "\n".join([begin, *lines, end]).replace(lines[-1], lines[-1] + "="), "url": "a/b"}).replace("=", "\\u003d").replace("+", "\\u002B").replace("/", "\\/")})
        self.put("new.py")
        place, shown = self.copy(self.start(), "short.py", "sign.php", "gson.json", "even.php", "even.py")
        self.assertFalse([part for line in lines for part in line.replace("+", "/").split("/") if part in shown])
        self.assertEqual((place / "even.php").read_text().count('\\n" .\n  "'), 3)
        for name in ("short.py", "even.py"):
            self.assertEqual(eval((place / name).read_text().split("=", 1)[1]).count(b"\n"), (self.root / name).read_text().count("\\n"))
        self.assertEqual(json.loads((place / "gson.json").read_text())["url"], "a/b")

    def test_a_private_key_put_together_in_code_is_covered_to_its_end(self):
        begin, end, first, last = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----", [f"{drawn('', 58)}/{drawn('', 9)[:5]}" for _ in range(2)], "Rk3v"
        ways = {"plus.py": lambda rows: "pem = " + " + ".join(repr(row + "\n") for row in rows),
                "add.py": lambda rows: "pem = ''\n" + "\n".join(f"pem += '{row}\\n'  # it's one more line" for row in rows),
                "append.py": lambda rows: "k = []\n" + "\n".join(f"k.append('{row}\\n')" for row in rows) + "\npem = ''.join(k)",
                "f.py": lambda rows: "pem = (" + "\n".join(f"f'{row}\\n'" for row in rows) + ")",
                "one.py": lambda rows: "pem = '" + "\\n".join(rows[:-1]) + "\\n' + '" + rows[-1] + "'",
                "moved.py": lambda rows: "pem = '" + "\\n' + '".join(rows[:-1]) + "' + '\\n" + rows[-1] + "'",
                "last.py": lambda rows: "pem = ('" + "\\n'\n  '".join(rows[:-1]) + "\\n" + rows[-1] + "')",
                "named.py": lambda rows: "\n".join(f"l{n} = '{row}'" for n, row in enumerate(rows)) + "\npem = '\\n'.join([" + ", ".join(f"l{n}" for n in range(len(rows))) + "])",
                "space.py": lambda rows: "pem = '''" + "\n".join([*rows[:-2], rows[-2] + " ", rows[-1]]) + "'''"}
        self.project()
        for keys in ([first[0]], [first[1]], [*first, last + "=="]):
            rows = [begin, *keys, end]
            for name, make in ways.items():
                self.put(name, make(rows) + "\n")
            place, shown = self.copy(self.start(), *ways)
            self.assertFalse([key for key in keys if key[-8:] in shown] + [last] * (last in shown))
            for name in ways:
                made = {}
                exec((place / name).read_text(), made)
                got = [row.strip() for row in made["pem"].strip().split("\n")]
                self.assertEqual(([got[0], got[-1]], [len(row) for row in got]), ([begin, end], [len(row) for row in rows]), name)
            self.assertEqual((place / "add.py").read_text().count("# it's one more line"), len(rows))
        module = script()
        found = module.Keys()
        texts = [f"{begin}\n{key}\n{end}\n" for key in first]
        found.learn("".join(texts))
        self.assertNotEqual(*map(found.cover, texts))              # one key instead of another is a change, and it has to be seen

    def test_a_key_is_remembered_to_the_end_of_the_run(self):
        self.project()
        key = drawn("", 40)
        self.put("app.py", f"API_KEY = '{key}'\n")
        run = self.start("--loop")
        self.call("review", run)
        for text in (f"connect('{key}')\n", f"connect('{key}')\nx = 1\n"):         # in the second round its name is gone, in the third even the state before does not know it
            self.put("app.py", text)
            self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::connect")
            self.call("review", run)
            self.assertNotIn(key[-9:], json.dumps(self.seen()))
        self.assertIn("connect('0000", self.seen()["diff"])

    def test_a_key_is_remembered_from_a_state_nobody_has_reviewed(self):
        self.project()
        self.put("app.py", "x = 2\n")
        run, key = self.start(), drawn("", 40)
        self.put("app.py", f"API_KEY = '{key}'\n")
        self.assertIn("внутри файлов: app.py", self.call("review", run, code=1))
        self.put("app.py", f"connect('{key}')\n")                 # it was told, and then lost its name
        self.put("late.py")
        self.assertIn("новые файлы", self.call("review", run, "--seen", code=1))       # one more stop: the state before is not the last one any more
        self.call("review", run, "--seen")
        self.assertIn("connect('0000", self.seen()["diff"])
        self.assertNotIn(key[-9:], json.dumps(self.seen()))
        other = drawn("", 40)
        self.put("app.py", f"API_KEY = '{other}'\n")
        self.call("snap", run)
        self.put("app.py", f"connect('{other}')\n")
        self.call("prepare", run, "opus", "--seen")
        self.assertNotIn(other[-9:], (run / "copies/opus/app.py").read_text())

    def test_a_key_is_named_before_it_is_shown(self):
        late = drawn("", 40)
        self.project(**{"late.py": f"x = '{late}'\n"})
        self.put("new.py")
        run = self.start("--loop")
        self.put("late.py", f"api_key = '{late}'\npassword = 'simple'\n")                      # it has been there all the time, but nobody could know that it is a key
        self.put("app.py", f"TOKEN = '{drawn('gh' + 'p_', 36)}'\npassword = 'qwerty'\n")
        said = self.call("review", run, code=1)
        self.assertIn("Появились ключи или пароли внутри файлов: app.py, late.py", said)
        self.assertNotIn("новые файлы", said)
        self.assertFalse(list(self.fake.glob("seen-*")))
        self.call("review", run, "--seen")
        self.put("more.py", f"TOKEN = '{drawn('gh' + 'p_', 36)}'\n")
        said = self.call("close", run, "--scenarios", "1/1", "--fixed", "more.py::TOKEN")
        self.assertIn("проверяющий их увидит: more.py. Появились ключи или пароли внутри файлов: more.py", said)
        self.call("review", run)                                  # it has just been said

    def test_keys_of_both_states_are_named(self):
        key, other = drawn("gh" + "p_", 36), drawn("", 40)
        self.project(**{"old.py": f"K = '{key}'\n", "app.py": f"T = '{other}'\n", ".gitignore": ".venv\n"})
        self.put(".venv/pyvenv.cfg", "home = /usr/bin\n")
        self.put(".venv/lib/python3.12/site-packages/own/config.py", f"K = '{key}'\n")
        (self.root / ".venv/lib/python3.12/site-packages/own/config.py").chmod(0o555)
        (self.root / "old.py").unlink()
        self.put("new.py")
        run = self.start()
        self.assertIn("old.py", self.line("Внутри файлов есть ключи"))
        (run / "request.md").write_text(f"Подключи API_KEY={other}")
        self.assertIn("внутри файлов: app.py", self.call("review", run, code=1))      # at the start nobody could know it
        self.plan(error="test failure")
        said = self.call("review", run, "--seen", code=3)
        self.assertIn("old.py", said.split("ключи внутри")[1].split("Ревью не состоялось")[0])      # said before the code has gone, not after a good answer
        place, shown = self.copy(run, "app.py", ".venv/lib/python3.12/site-packages/own/config.py")
        self.assertFalse([one for one in (key, other) if one[-9:] in shown])
        self.assertEqual((place / ".venv/lib/python3.12/site-packages/own/config.py").stat().st_mode & 0o555, 0o444 if WINDOWS else 0o555)
        for n in range(13):
            self.put(f".venv/lib/python3.12/site-packages/own/part{n}.py", f"K = '{key}'\n")
        self.assertIn("keys.txt", self.call("review", run, "--seen", code=3))
        self.assertIn(".venv/lib/python3.12/site-packages/own/part7.py", (run / "keys.txt").read_text().splitlines())

    def test_samples_words_and_public_things_stay(self):
        ordinary = {
            "docs/setup.md": "export OPENAI_API_KEY=sk-your-api-key-goes-here-please\nKEY=sk-ant-xxxxxxxxxxxxxxxxxxxxxxxx\nGITHUB_TOKEN=ghp_your_own_token_goes_here\nAWS_ID=AKIAIOSFODNN7EXAMPLE\npostgres://postgres:postgres@localhost/db and postgres://user:password@host/db and mysql://root:my-secret-pw@db and redis://u:password123@db and redis://:SET_ME_ON_SERVER_2@db and redis://:__CHANGE_ME__openssl_rand_hex__@db and mysql://app:!ChangeMe!@db and redis://:S3_SECRET_KEY_2@db and redis://:%PASSWORD%@db and redis://u:&lt;password&gt;@db\nGITLAB_TOKEN=glp" + "at-your_token_goes_here\n",
            "api.ts": "async function signIn(credentials: SignInWithIdTokenCredentials2, token: GetTokenFromRequestHeader) {}\nconst key = getTokenFromRequest2024Header(a)\nsign({ key: ed25519PrivateKeyBytes, secret: hmacSha256Secret512, token: base64EncodedKey256Bit })\nconst cacheKey = Keys.UserIdByOrgId2x4;\nconst mapKey = getUserIdByOrgIdV2;\nif (e.key === `UIKeyInputUpArrow`) {}\nexport const HASH_KEY = 0x9E3779B97F4A7C15;\n",
            "url.py": "key = self.idToUrlMapV2x\nHASH_KEY = 0x9E3779B97F4A7C15\nfrom transformers import AutoTokenizer, Qwen3MoeForCausalLM\nurl = 'http://localhost:3000?email=user@test.dev'\n",
            "migration.php": "ALTER TABLE a DROP FOREIGN KEY FK_8D93D649F5B7AF75;\nUNIQUE KEY `UNIQ_8D93D649E7927C74` (`email`),\n", "go.sum": "github.com/howeyc/gopass v0.0.0-20210920133722-c8aef6fb66ef/go.mod h1:x\ngithub.com/keybase/go-keychain v0.0.0-20190712205309-48d3d31d256d\ngithub.com/keybase/go-keychain v1.2.4-0.20190712205309-48d3d31d256d\n", "pair.cpp": "KeyPair secp256k1KeyPair;\nvoid sign(KeyPair secp256k1KeyPair) {}\nvar PrivateKey secp256k1PrivKey\nToken oAuth2TokenV2ToV1 = x;\nprivate SecretKey aes256CbcHmacSha512;\n",
            "dump.sql": "CREATE TABLE a (\n  UNIQUE KEY `UNQ_8D93D649E7927C748D93D649E7927C74` (`a`),\n  KEY `idx_8d93d649e7927c74` (`b`)\n);\nCREATE TABLE b (c int, KEY users_8D93D649E7927C74 (c));\nalter table a drop foreign key fk_8d93d649f5b7af75;\nALTER TABLE a DROP KEY UX_8D93D649E7927C74;\n", "package.json": '{"design-tokens": "0.0.0-20231101-' + '5f4dcc3b5aa7"}\n',
            "model.py": "tokenizer = AutoTokenizer.from_pretrained('Cohere2ForAI/c4ai-command-r-v01')\nurl = '/callback#access_token=test-token&refresh_token=test-refresh&expires_in=3600'\n",
            "token.sol": f"function keys(Bytes32ToBytes32Map storage map) internal view {{}}\nthis.token = this.erc1363ReturnFalseMock2x;\nthis.token = this.erc1363ReturnFalseOnErc20Mock;\naddress constant TOKEN = 0x{drawn('', 40, self.HEX)};\n", "Dockerfile": f"ENV GPG_KEY={drawn('', 40, self.HEX)}\nRUN gpg --recv-keys {drawn('', 40, self.HEX)}\n",
            "bun.lock": f'"js-tokens": ["js-tokens@4.0.0"],\n"token": "sha512-{drawn("", 86)}=="\n',
            "test_marks.py": f"assert pem.startswith('-----BEGIN {'PRIVATE KEY'}-----')\ndigest = '{drawn('', 44)}'\nwrapped = wrapPrivateKeyWithPassphrase(digest)\nassert readCertificateFromStore(wrapped) == 1\nassert pem.endswith('-----END {'PRIVATE KEY'}-----')\n",
            "pem.md": "-----BEGIN " + "PRIVATE KEY-----\n" + ("x" * 64 + "\n") * 3 + "-----END " + "PRIVATE KEY-----\n",
            "ci.yml": f"uses: docker://node:22.11.0-alpine@sha256:{drawn('', 64, self.HEX)}\nuses: actions/create-github-app-token@{drawn('', 40, self.HEX)}\n",
            "db.py": "url = f'postgres://{user}:{password}@{host}/db'\nother = 'postgres://%s:%s@db' % pair\nthird = 'mysql://$user:$password@db'\nfourth = 'mysql://$$USER:$$DB_PASS2@db' + 'redis://:%(password)s@db' + 'redis://:%s%s%s@db'\nsecret_name = 'My-Component_nameForV2-Beta'\nS3_KEY = 'Exports/2024/Q1/V2/Full'\n# схема://логин:пароль@хост\n",
            "other.txt": "ruby = 'postgres://app:#{password}@db'\nswift = 'postgres://app:\\(password)@db'\nshell = redis://u:${PASS}x@db redis://u:$env:PASSWORD@db\n",
            "style.css": ".sk-folding-cube-animation-delay-2 { color: red }\n.fc-resourceDayGridMonth-view {}\n.disk-usage-by-folder-name-2024 {}\n",
            "install.sh": f"KEY_FPR={drawn('', 40, '0123456789ABCDEF')}\nPUBLIC_KEY_HEX={drawn('', 64, self.HEX)}\ntoken_expires=20261231T235959Z\n",
            "lock.txt": "https://files.pythonhosted.org/packages/ghp_import-2.1.0-py3-none-any.whl\n",
            "lock.json": json.dumps({"integrity": "sha512-" + drawn("", 86) + "==", "commit": drawn("", 40, self.HEX), "id": "550e8400-e29b-41d4-a716-446655440000"}),
            "test_bot.py": "TOKEN = '1234567890" + ":AAF-some-Token-made-up-1'\n",
            "logo.md": "![](data:image/png;base64," + "".join(drawn("", 76) for _ in range(40)) + ")\n"}
        self.project(**ordinary)
        self.put("new.py")
        run = self.start()
        self.assertEqual(self.line("Внутри файлов есть ключи"), "")
        place, _ = self.copy(run)
        for name, text in ordinary.items():
            self.assertEqual((place / name).read_text(), text, name)

    def test_a_key_that_came_with_a_fix_is_covered_too(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        key = drawn("gh" + "p_", 36)
        self.put("app.py", f"token = '{key}'\n")
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::token")
        self.assertIn("app.py", self.call("review", run).split("ключи внутри")[1].splitlines()[0])
        self.assertIn("+token = 'gh" + "p_0000", self.seen()["diff"])
        self.assertNotIn(key[-9:], self.seen()["diff"])
        self.put("app.py", f"token = '{drawn('gh' + 'p_', 36)}'\n")
        self.assertIn("ЕЩЁ КРУГ", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::token"))       # another key is a change too

    def test_settings_of_an_environment_are_searched_as_well(self):
        self.project(**{".gitignore": ".venv\n"})
        self.put(".venv/pyvenv.cfg", "home = /usr/bin\n")
        self.put(".venv/pip.conf", "[global]\r\nindex-url = https://build:" + "S3cret!word" + "@pypi.example.org/simple\r\n")
        (self.root / ".venv/pip.conf").chmod(0o444)
        self.put(".venv/bin/postactivate", f"export API_TOKEN={drawn('', 40)}\n")
        self.put(".venv/bin/activate", f"deactivate () {{\n}}\nexport MY_TOKEN='{drawn('', 40)}'\nexport DB=postgres://app:{'S3' + 'cret'}@db\n")
        self.put("new.py", "login('build', 'S3cret" + "!word')\n")
        place, _ = self.copy(self.start())
        self.assertRegex((place / ".venv/pip.conf").read_bytes(), rb"\]\r\nindex-url = https://build:" rb"0{10}1@pypi.example.org/simple\r\n")
        self.assertEqual((place / "new.py").read_text(), "login('build', '00000000001')\n")
        self.assertIn("export MY_TOKEN='0000", (place / ".venv/bin/activate").read_text())
        self.assertIn("export DB=postgres://app:0000", (place / ".venv/bin/activate").read_text())
        self.assertIn("export API_TOKEN=0000", (place / ".venv/bin/postactivate").read_text())
        self.assertIn("S3cret!word", (self.root / ".venv/pip.conf").read_text())

    def test_nothing_in_this_project_looks_like_a_key(self):
        """A reviewer gets zeros instead, and then these very tests would fail in the copy."""
        keys = script().Keys()
        for path in (path for pattern in ("*.md", "*.py") for path in HERE.parent.rglob(pattern) if ".reviewer" not in path.parts):
            keys.learn(path.read_text(encoding="utf-8"))
        self.assertEqual(list(keys.found), [])

    def test_a_key_that_lies_across_two_pieces_of_a_file_is_found(self):
        self.project(**{".gitignore": "node_modules\n"})
        key = drawn("", 70_000)
        self.put("new.py", f'api_key = "{key}"\n')
        self.put("node_modules/pkg/data.bin", "\0" * (2 ** 24 - 69_990) + key)
        run = self.start()
        self.call("prepare", run, "opus")
        self.assertFalse(key.encode() in (run / "copies/opus/node_modules/pkg/data.bin").read_bytes())

    def test_thousands_of_keys_are_found_like_one(self):
        m = script()
        few, many = m.Keys(), m.Keys()
        words = [drawn("", length) for length in (16, 17, 24, 40, 64) for _ in range(40)] + ["S3cret!", "короткий" + "1", "a b" * 6, "pa$$" + "word" * 5, drawn("x-", 20) + "="]
        for number, word in enumerate(words):
            many.found[word] = (False, -len(word), number + 1)
        texts = [f"{a}{word}{b}" for word in words for a, b in (("", ""), ("x", "y"), ("TOKEN=", ";"), ("\n" * 3, " "), ("a" * 50, "b" * 50))] + [word[:-1] for word in words] + [word[1:] for word in words] + ["", "a" * 100, "nothing here"]
        for number, text in enumerate(texts):
            self.assertEqual(many.finder()(text.encode()) if number < 3 else holds(text.encode()), any(word in text for word in words), text)
            holds = many.finder() if number < 3 else holds
        few.found = {word: many.found[word] for word in words[:3]}
        self.assertEqual([few.finder()(text.encode()) for text in texts[:60]], [any(word in text for word in words[:3]) for text in texts[:60]])

    def test_no_text_makes_the_search_hang(self):
        self.project(**{"words.txt": "key" * 150_000 + "=", "rows.json": "[" + '{"key":"a","value":1},' * 60_000 + "]\n", "pairs.txt": "key=" * 100_000 + "?\n" + "key=aaaaaaaaaaaaaaaa&" * 20_000 + "?\n", "begins.txt": ("-----BEGIN " + "PRIVATE KEY-----\n") * 5000 + "Name: a: B: c: D: e\n" * 5000, "urls.txt": "".join(f"db://a:{word * 60}!@\n" for word in ("пароль", "my", "password", "x", "__"))})
        self.put("new.py")
        self.start()                                              # "call" gives no command more than that

    @unittest.skipIf(WINDOWS, "there a script cannot stand in for git")
    def test_a_failed_search_for_keys_is_not_silent(self):
        self.project()
        self.put("new.py")
        folder = self.box / "broken"
        folder.mkdir()
        self.env["PATH"], real = f"{folder}:{self.env['PATH']}", shutil.which("git")
        for end in ("exit 128", "kill -KILL $$"):
            (folder / "git").write_text(f"#!/bin/sh\nfor a in \"$@\"; do [ \"$a\" = cat-file ] && {end}; done\nexec {real} \"$@\"\n")
            (folder / "git").chmod(0o755)
            self.assertIn("Поиск ключей", self.call("start", code=1))


class Safe(Case):
    def test_clearing_the_copies_does_not_follow_a_link(self):
        """A helper without a fence may have left one there, and behind it lies what is not ours."""
        self.project()
        self.put("new.py")
        for name, *command in (("copies/some", "finish", "--unseen", "a test"), ("copies", "finish", "--unseen", "a test"), ("copies", "prepare", "opus"), ("copies", "reviewed", "opus", "--findings", "0")):
            with self.subTest(name, command=command[0]):
                away = Path(tempfile.mkdtemp(dir=self.box))
                (away / "opus").mkdir()
                for file in ("f", "opus/f"):
                    (away / file).write_text("real")
                (away / "f").chmod(0o400)
                run = self.start()
                if command[0] == "reviewed":
                    self.call("prepare", run, "opus")
                    (run / "copies").rename(run / "were")
                (run / name).parent.mkdir(exist_ok=True)
                link(run / name, away)
                self.call(command[0], run, *command[1:])
                self.assertEqual([(away / file).read_text() for file in ("f", "opus/f")], ["real", "real"])
                self.assertFalse((away / "f").stat().st_mode & 0o200)
                (away / "f").chmod(0o600)
                self.assertFalse(os.path.lexists(run / name) and script().linked(run / name))          # and the link itself is gone

    def test_what_is_written_beside_a_copy_lands_in_no_file_of_others(self):
        self.project()
        self.put("new.py")
        (self.box / "real").write_text("real")
        for join in (os.link, os.symlink)[:1 if WINDOWS else 2]:          # there a real link needs rights that not everybody has
            with self.subTest(join.__name__):
                run = self.start()
                (run / "copies").mkdir()
                join(self.box / "real", run / "copies/opus.json")
                self.call("prepare", run, "opus")
                self.assertEqual((self.box / "real").read_text(), "real")
        run = self.start()
        for name in ("prepare", "finish"):
            (run / "copies/opus.json/more").mkdir(parents=True)
            (run / "copies/opus").mkdir(exist_ok=True)
            self.call(name, run, *(["opus"] if name == "prepare" else ["--unseen", "a test"]))
            (run / "copies/opus.json").unlink(missing_ok=True)
        self.assertFalse((run / "copies").exists())

    def test_the_project_git_is_only_read(self):
        self.project()
        self.put("staged.py")
        self.git("add", "staged.py")
        self.put("app.py", "x = 2\n")
        state = lambda: (self.git("status", "--porcelain"), self.git("for-each-ref"), self.git("stash", "list"), (self.root / ".git/index").read_bytes(), sorted(str(p) for p in (self.root / ".git/objects").rglob("*")))
        before = state()
        run = self.start()
        self.call("review", run)
        self.call("snap", run)
        self.call("diff", run)
        self.assertEqual(state(), before)

    def test_a_setting_of_git_may_have_no_value(self):
        self.project()
        with (self.root / ".git/config").open("a") as settings:
            settings.write("[core]\n\tignorecase\n\tautocrlf\n\tprecomposeunicode\n")
        self.put("app.py", "x = 2\r\n")
        run = self.start()
        self.assertIn("app.py", self.line("Изменение"))
        (self.box / "gitconfig").write_text("[core]\n\tlongpaths\n\tautocrlf\n")
        self.env["GIT_CONFIG_GLOBAL"] = str(self.box / "gitconfig")
        self.call("prepare", run, "opus")

    def test_the_copy_shows_the_change_as_git_does(self):
        """Line ends, the right to be started, a link in place of a file, another commit of a nested repository: all this gets lost on the way over the disk."""
        self.project(**{"ends.py": "a\r\n", "run.sh": "#!/bin/sh\n", "link": "app.py", "same.txt": "x\n", ".gitattributes": "*.txt text eol=crlf\n"})
        self.git("config", "core.autocrlf", "true")
        self.git("config", "core.filemode", "false")
        self.put("ends.py", "a\n")
        self.git("add", "--renormalize", "ends.py")
        self.git("init", "-q", "nested")
        self.put("nested/b.js")
        self.commit(cwd=self.root / "nested")
        self.git("-c", "advice.addEmbeddedRepo=false", "add", "nested")
        self.git("update-index", "--add", "--chmod=+x", "run.sh", "--cacheinfo", f"120000,{self.git('rev-parse', 'HEAD:link').strip()},link")
        self.git("commit", "-qm", "nothing but this")
        self.git("checkout", "-q", "--", "link")
        run = self.start("--base", "HEAD~1")
        self.call("prepare", run, "opus")
        place = run / "copies/opus"
        self.assertEqual(self.git("diff", "--raw", "--no-abbrev", "HEAD~1", "HEAD", cwd=place), self.git("diff", "--raw", "--no-abbrev", "HEAD~1", "HEAD"))
        self.assertEqual(self.git("status", "--porcelain", cwd=place), "")
        self.assertEqual((place / "same.txt").read_bytes(), b"x\r\n")

    def test_files_that_a_filter_unpacks_are_no_change(self):
        """Git LFS keeps a note in git and the file itself on the disk. The reviewer gets the file, and git says nothing about it."""
        (self.box / "gitconfig").write_text("[filter \"big\"]\n\tclean = tr a-z A-Z\n\tsmudge = tr A-Z a-z\n")
        self.env["GIT_CONFIG_GLOBAL"] = str(self.box / "gitconfig")
        self.project(**{".gitattributes": "*.big filter=big\n", "model.big": "weights\n"})
        self.put("new.py")
        run = self.start()
        self.call("prepare", run, "opus")
        self.env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        self.assertEqual(((run / "copies/opus/model.big").read_text(), self.git("status", "--porcelain", cwd=run / "copies/opus")), ("weights\n", ""))

    def test_undo_returns_every_byte(self):
        """git itself would give a text back with the line ends from its settings."""
        (self.box / "gitconfig").write_text("[filter \"strip\"]\n\tclean = sed s/=.*/=/\n\tsmudge = cat\n[filter \"lfs\"]\n\tclean = tr a-z A-Z\n\tsmudge = tr A-Z a-z\n")
        self.env["GIT_CONFIG_GLOBAL"] = str(self.box / "gitconfig")
        self.project(**{"gone.py": "g = 1\n", ".gitattributes": "*.txt text eol=crlf\n*.ini filter=strip\n*.big filter=lfs -text\n"})
        self.git("update-index", "--skip-worktree", "gone.py")
        (self.root / "gone.py").unlink()
        texts = {"run.sh": "#!/bin/sh\necho\n", "run.bat": "a\r\nb\r\n", "mixed.py": "a\r\nb\n", "new/note.txt": "a\nb\n", "local.ini": "port=1\n", "new/model.big": "weights\n", **({} if WINDOWS else {'"q".py': "q\n", "two\nlines.py": "t\n"})}
        for value in ("true", "input", "false"):
            self.git("config", "core.autocrlf", value)
            self.git("config", "core.filemode", "false")
            for name, text in texts.items():
                self.put(name, text)
            (self.root / "run.sh").chmod(0o755)
            run = self.start()
            self.call("snap", run)
            for name in texts:
                self.put(name, "broken\n")
            (self.root / "run.sh").chmod(0o644)
            self.call("undo", run, *texts)
            self.assertEqual({name: (self.root / name).read_bytes().decode() for name in texts}, texts, value)
            self.assertTrue(os.access(self.root / "run.sh", os.X_OK) or WINDOWS)

    def test_a_change_of_many_files(self):
        """The names of all these files are longer than a command may be on Windows."""
        self.project()
        for number in range(500):
            self.put(f"packages/component-number-{number:03}/src/features/formatter/format.ts", f"export const a = {number}\n")
        self.start()
        self.assertIn("500 строк кода", self.line("Изменение"))

    def test_undo_returns_files_and_never_deletes_the_unknown(self):
        self.project(**{".gitignore": "local.py\n", "имя с [1] пробелом.py": "a = 1\n", "gone.py": "b = 1\n"})
        self.put("app.py", "task = 1\n")
        self.put(".env", "KEY=only copy\n")
        self.put("local.py", "only copy\n")
        run = self.start()
        self.call("snap", run)
        self.put("app.py", "broken\n")
        self.put("имя с [1] пробелом.py", "broken\n")
        self.put("extra.py")
        (self.root / "gone.py").unlink()
        self.call("undo", run, "app.py", "имя с [1] пробелом.py", "extra.py", self.root / "gone.py")
        self.assertEqual((self.root / "app.py").read_text(), "task = 1\n")
        self.assertEqual((self.root / "имя с [1] пробелом.py").read_text(), "a = 1\n")
        self.assertTrue((self.root / "gone.py").exists())
        self.assertFalse((self.root / "extra.py").exists())
        for name in (".env", "local.py", "../fake/plan.json", "."):
            self.assertIn("снимок не знает", self.call("undo", run, name, code=1))
        self.assertTrue((self.root / ".env").exists() and (self.root / "local.py").exists() and (self.fake / "plan.json").exists())

    def test_undo_keeps_what_lay_there(self):
        self.project(**{".gitignore": "local.txt\n", "src/a.py": "a = 1\n", "file": "x\n"})
        self.put("local.txt", "only copy\n")
        self.put("new.py")
        run = self.start()
        self.call("snap", run)
        kept = lambda name: [p.read_text() for p in run.glob(f"undone/*/{name}")]
        self.put("new.py", "written by the user meanwhile\n")
        self.call("undo", run, "new.py")
        self.assertEqual(((self.root / "new.py").read_text(), kept("new.py")), ("x = 1\n", ["written by the user meanwhile\n"]))
        self.put(".gitignore", "")
        self.assertIn("до исправления этого не было: local.txt", self.call("undo", run, "local.txt"))      # known only now
        self.assertEqual(kept("local.txt"), ["only copy\n"])
        (self.root / "file").unlink()
        self.put("file/only.pdf", "only copy\n")
        self.call("undo", run, "file")
        self.assertEqual(((self.root / "file").read_text(), kept("file/only.pdf")), ("x\n", ["only copy\n"]))
        (self.root / "src/a.py").unlink()
        (self.root / "src").rmdir()
        self.put("src", "only copy\n")
        self.call("undo", run, "src/a.py")
        self.assertEqual(((self.root / "src/a.py").read_text(), kept("src")), ("a = 1\n", ["only copy\n"]))
        self.put("new.py", "twice named\n")
        self.call("undo", run, "new.py", "./new.py")
        self.assertIn("twice named\n", kept("new.py"))
        for order in (("file", "file/file"), ("file/file", "file")):       # one name inside another
            (self.root / "file").unlink()
            self.put("file/file", f"{order}\n")
            self.call("undo", run, *order)
            self.assertEqual((self.root / "file").read_text(), "x\n")
            self.assertIn(f"{order}\n", kept("file/file"))
        for path in (self.root / "src/a.py", self.root / "src"):
            path.unlink() if path.is_file() else path.rmdir()
        (self.box / "outside").mkdir()
        (self.box / "outside/a.py").write_text("of another project\n")
        link(self.root / "src", self.box / "outside")
        self.call("undo", run, "src/a.py")
        self.assertEqual(((self.root / "src/a.py").read_text(), (self.box / "outside/a.py").read_text()), ("a = 1\n", "of another project\n"))
        self.assertIn(f"{run.as_posix()}/undone", self.call("finish", run))
        self.assertEqual(kept("local.txt"), ["only copy\n"])

    def test_undo_means_the_file_of_this_folder(self):
        self.project(**{"src/a.py": "a = 1\n"})
        self.put("src/a.py", "a = 2\n")
        run = self.start("--paths", "a.py", cwd=self.root / "src")
        self.call("snap", run)
        self.put("src/a.py", "broken\n")
        self.put("a.py", "mine\n")
        self.call("undo", run, "a.py", cwd=self.root / "src")
        self.assertEqual(((self.root / "src/a.py").read_text(), (self.root / "a.py").read_text()), ("a = 2\n", "mine\n"))
        (self.root / "src/a.py").unlink()                          # and still does when the file is gone
        self.call("undo", run, "a.py", cwd=self.root / "src")
        self.assertEqual(((self.root / "src/a.py").read_text(), (self.root / "a.py").read_text()), ("a = 2\n", "mine\n"))
        (self.root / "src/a.py").unlink()
        self.start("--paths", "a.py", cwd=self.root / "src")
        self.assertIn("Файлы: src/a.py", self.said)
        self.put("src/b.py")
        run = self.start("--loop", "--paths", "a.py", "src/b.py", cwd=self.root / "src")
        self.assertIn("Файлы: src/a.py, src/b.py", self.said)
        self.assertIn("src/typo.py", self.call("start", "--paths", "a.py", "typo.py", cwd=self.root / "src", code=1))
        self.call("review", run)
        self.put("src/b.py", "y = 1\n")
        self.call("close", run, "--scenarios", "1/1", "--fixed", "src/b.py::y", cwd=self.root / "src")
        self.assertEqual(json.loads((run / "run.json").read_text())["rounds"][0]["fixed"], ["src/b.py::y"])

    def test_without_git_a_file_is_named_before_it_is_fixed(self):
        self.bare(**{"tool.py": "tool = 1\n", "helper.py": "".join(f"v{i} = {i}\n" for i in range(150)), "other.py": "other = 1\n"})
        run = self.start("--loop", "--files", "tool.py")
        self.call("review", run)
        self.put("sub/private.txt")
        for folder in (self.root, self.root / "sub"):
            self.assertIn("по именам", self.call("snap", run, ".", cwd=folder, code=1))
        self.call("snap", run, "helper.py")
        self.put("helper.py", "broken\n")
        self.call("undo", run, "helper.py")
        self.assertIn("v149 = 149", (self.root / "helper.py").read_text())
        self.put("helper.py", (self.root / "helper.py").read_text() + "fixed = 1\n")
        self.put("other.py", "other = 2\n")                       # forgotten: its former text is nowhere
        said = self.call("close", run, "--scenarios", "1/1", "--fixed", "helper.py::fixed", "other.py::other")
        self.assertIn("ЕЩЁ КРУГ", said)
        self.assertIn("добавили 1 строк", said)
        self.assertIn("снимок не знает", self.call("undo", run, "other.py", code=1))
        self.assertTrue((self.root / "other.py").exists())
        self.call("review", run)
        self.assertIn("+fixed = 1", self.seen()["diff"])
        self.assertNotIn("v7 = 7", self.seen()["diff"])
        self.assertIn("+other = 2", self.seen()["diff"])
        (self.root / "helper.py").unlink()
        self.call("snap", run, "helper.py", "tool.py")             # known already: what it was stays in the history
        self.call("close", run, "--scenarios", "1/1", "--fixed", "helper.py::all")
        self.call("review", run)
        self.assertIn("deleted file", self.seen()["diff"])

    def test_without_git_a_file_of_the_fix_does_not_vanish_silently(self):
        self.bare(**{"tool.py": "tool = 1\n"})
        run = self.start("--loop", "--files", "tool.py")
        self.call("review", run)
        self.call("snap", run, "extra.py")
        self.put("extra.py")
        self.call("close", run, "--scenarios", "1/1", "--fixed", "extra.py::x")
        self.call("review", run)
        (self.root / "extra.py").unlink()
        self.call("snap", run, "extra.py")
        self.assertIn("--fixed пуст", self.call("close", run, "--scenarios", "1/1", code=1))

    def test_a_name_of_a_copy_is_only_a_name(self):
        self.project()
        self.put("new.py")
        self.put("scratch/only.txt", "only copy\n")
        run = self.start()
        for name in (self.root / "scratch", "..", "../..", "codex"):
            self.call("prepare", run, name, code=1)
        self.assertTrue((self.root / "scratch/only.txt").exists() and (run / "run.json").exists())

    def test_started_from_a_git_hook(self):
        self.project()
        self.put("app.py", "staged = 1\n")
        self.git("add", "app.py")
        self.put("app.py", "later = 1\n")
        self.put("new.py")
        self.env["GIT_INDEX_FILE"], self.env["GIT_DIR"] = str(self.root / ".git/index"), str(self.root / ".git")
        run = self.start()
        self.call("review", run)
        del self.env["GIT_INDEX_FILE"], self.env["GIT_DIR"]
        self.assertEqual((self.git("show", ":app.py"), self.git("ls-files")), ("staged = 1\n", "AGENTS.md\napp.py\n"))
        self.assertIn("+later = 1", self.seen()["diff"])

    def test_texts_and_names_that_are_not_utf_8(self):
        self.project()
        odd = self.root / (unicodedata.normalize("NFD", "йод.php") if MAC or WINDOWS else os.fsdecode(b"\xef\xf0\xe8.php"))      # only Linux has such names, others have letters made of two signs
        odd.write_bytes("// привет\n".encode("cp1251"))
        run = self.start("--loop")
        self.call("review", run)
        self.call("snap", run)
        odd.write_bytes("// пока\n".encode("cp1251"))
        for command in (("diff", run), ("close", run, "--scenarios", "1/1", "--fixed", f"{odd}::x"), ("review", run), ("status", run)):
            self.call(*command)

    def test_an_unreadable_change_is_not_a_clean_one(self):
        self.project(**{"config.py": "old = 1\n"})
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.put("config.py", "old = 2\n")
        self.closed_to_everybody(self.root / "config.py")
        self.assertIn("Снимок кода не получился", self.call("close", run, "--scenarios", "1/1", code=1))

    def test_a_folder_nobody_can_write_to_does_not_stay(self):
        self.project()
        self.put("new.py")
        run = self.start()
        for name in ("opus", "judge"):
            self.call("prepare", run, name)
            (run / f"copies/{name}/closed").mkdir()
            (run / f"copies/{name}/closed/a").write_text("a")
            for path in (run / f"copies/{name}/closed/a", run / f"copies/{name}/closed"):
                path.chmod(0o555)
        self.call("prepare", run, "opus")
        self.call("finish", run)
        self.assertFalse((run / "copies").exists())

    def test_a_failed_snapshot_is_not_silent(self):
        self.project()
        self.put("new.py")
        run = self.start()
        (run / "shadow.git/index.lock").write_text("")
        self.assertIn("Снимок кода не получился", self.call("snap", run, code=1))

    def test_an_update_does_not_break_a_run_that_has_begun(self):      # the skill is one for all sessions, and a run lasts for hours
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.put("app.py", "y = 1\n")
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::y")
        former = json.loads((run / "run.json").read_text())
        for name in ("paths", "attempts", "tried", "prepared", "coded", "shown", "asked", "keyed", "named", "studied", "exact", "left"):
            del former[name]
        for name in ("autocrlf", "eol", "ignorecase", "longpaths", "precomposeunicode", "symlinks"):
            subprocess.run(["git", "--git-dir", str(run / "shadow.git"), "config", "--unset-all", f"core.{name}"], env=self.env)
        (run / "run.json").write_text(json.dumps({**former, "rounds": [{"fixed": ["app.py::y"], "scenarios": "1/1", "verdict": "ЕЩЁ КРУГ"}]}))
        self.call("prepare", run, "opus", code=1)                  # it does not remember which files it has named
        self.call("prepare", run, "opus", "--seen")
        self.call("undo", run, "app.py")
        self.assertIn("return sum(a)", (self.root / "app.py").read_text())
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))

    def test_finish_leaves_only_the_log(self):
        self.project()
        self.put("new.py")
        run = self.start()
        self.call("prepare", run, "judge")
        self.call("finish", run)
        self.assertEqual(sorted(p.name for p in run.iterdir()), ["log.md", "request.md", "run.json", "scenarios.md", "task-judge.md"])


class Rounds(Case):
    def fix(self, n):
        self.put("app.py", f"def total(a):\n    return sum(a) + {n}\n")

    def test_the_loop_narrows_and_ends_when_nothing_is_left(self):
        self.project()
        self.put("big.py", "".join(f"v{i} = {i}\n" for i in range(120)))
        run = self.start("--loop")
        self.assertIn("больше 100 строк", self.said)
        self.call("review", run)
        self.assertIn("v7 = 7", self.seen()["diff"])
        self.assertIn("была и до этого изменения", self.seen()["task"])
        self.fix(5)
        self.assertIn("--fixed пуст", self.call("close", run, "--scenarios", "1/1", code=1))
        self.assertIn("ЕЩЁ КРУГ", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total"))
        self.assertIn("ещё не было ревью", self.call("close", run, "--scenarios", "1/1", code=1))
        self.call("review", run)
        self.assertIn("sum(a) + 5", self.seen()["diff"])
        self.assertNotIn("v7 = 7", self.seen()["diff"])
        self.assertIn("только об ошибках, которые внесло само изменение", self.seen()["task"])
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))
        self.assertIn("Круги закончены", self.call("review", run, code=1))

    def test_the_loop_stops_after_three_rounds(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        for n, verdict in ((1, "ЕЩЁ КРУГ"), (2, "ЕЩЁ КРУГ"), (3, "СТОП: прошло кругов: 3")):
            self.call("review", run)
            self.fix(n)
            self.assertIn(verdict, self.call("close", run, "--scenarios", "2/2", "--fixed", f"app.py::part{n}"))
        self.assertIn("Круги закончены", self.call("review", run, code=1))
        self.assertIn("sum(a) + 3", (self.call("prepare", run, "judge"), self.git("diff", "HEAD~1", "HEAD", cwd=run / "copies/judge"))[1])

    def test_a_fix_that_only_deletes_is_noticed(self):
        self.project(**{"two.py": "a = 1\nb = 2\n"})
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.put("two.py", "a = 1\n")
        self.assertIn("two.py", self.call("close", run, "--scenarios", "1/1", code=1))

    def last(self, *options, more="", **files):
        """A run whose rounds are over and whose last fix nobody has seen yet. These files were being changed before it began."""
        self.project(more=more, **files)
        for name, text in {"new.py": "x = 1\n", **{name: text * 2 for name, text in files.items()}}.items():
            self.put(name, text)
        run = self.start(*options)
        self.assertIn("Путь: короткий", self.said)
        self.call("review", run)
        self.fix(1)
        self.assertIn("ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total"))
        self.call("review", run)
        self.fix(2)
        self.assertIn("ПОСЛЕДНИЙ ВЗГЛЯД", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total"))
        return run

    def look(self, run, *options):
        """The second judge looks: what he is shown."""
        self.call("prepare", run, "fixes", *options)
        diff = self.git("diff", "HEAD~1", "HEAD", cwd=run / "copies/fixes")
        self.assertIn("последний взгляд", self.call("reviewed", run, "fixes", "--findings", 1))
        return diff

    def answered(self, run, *rows, options=()):
        """The second judge looks at the fixes and answers for the scenarios. What the script says to that."""
        self.call("prepare", run, "fixes", *options)
        (run / "copies/fixes/.reviewer/scenarios.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
        return self.call("reviewed", run, "fixes", "--findings", 1)

    def test_the_judge_of_the_fixes_has_the_code_before_all_of_them(self):
        """Without it he cannot tell what a fix has broken from what never worked, and a fix that was taken back looks to him like a new mistake. What is closed or covered is so in this state as well."""
        self.project(more="- Закрыть от проверяющего: *.sql\n", **{"keys.py": "x = 1\n"})
        key = "sk-proj-" + "Zk4Qw9Lm2Rt7Yb3Nc8Vx5Hj6" * 2
        self.put("keys.py", f"key = '{key}'\n")
        for name in ("new.py", "dump.sql", "gone.py"):
            self.put(name)
        self.git("add", "dump.sql")
        run = self.start()
        self.call("review", run)
        self.fix(1)
        self.put("keys.py", "key = load()\n")
        self.git("rm", "-qf", "dump.sql")
        (self.root / "gone.py").unlink()
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total", "keys.py::key", "gone.py")
        copy = run / "copies/fixes"
        self.call("prepare", run, "fixes")
        self.assertEqual(self.git("log", "--format=%s", cwd=copy), "after\nbefore\n")          # nobody has fixed anything before
        self.assertIn("Кто и как пользуется проектом: личный бот, один человек", (run / "task-fixes.md").read_text(encoding="utf-8"))          # or he can only guess what is rare
        self.call("reviewed", run, "fixes", "--findings", 1)
        self.fix(2)
        self.assertIn("ПОСЛЕДНИЙ ВЗГЛЯД", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total"))
        self.call("prepare", run, "fixes")
        self.assertEqual(self.git("log", "--format=%s", cwd=copy), "after\nbefore\nfirst\n")
        self.assertEqual([self.git("show", f"{state}:app.py", cwd=copy).splitlines()[-1] for state in ("HEAD~2", "HEAD~1", "HEAD")], ["    return sum(a)", "    return sum(a) + 1", "    return sum(a) + 2"])
        self.assertEqual({*self.git("ls-tree", "-r", "--name-only", "HEAD~2", cwd=copy).split()} - {*self.git("ls-tree", "-r", "--name-only", "HEAD", cwd=copy).split()}, {"gone.py"})
        self.assertRegex(self.git("show", "HEAD~2:keys.py", cwd=copy), "^key = 'sk-proj-0+1'")
        self.assertNotIn(key, self.git("log", "-p", "--all", cwd=copy))
        self.call("prepare", run, "judge", "--urgent", "x")
        self.assertEqual(self.git("log", "--format=%s", cwd=run / "copies/judge"), "after\nbefore\n")

    def test_a_scenario_that_the_judge_calls_broken_has_not_passed(self):
        """The author counts what he has started himself, and that is seldom where it breaks."""
        self.project(critical="да")
        self.put("new.py")
        for rows, more, verdict, words in ((("2 | нарушен | обычно | сломало исправление | пустой список падает",), ["1/2"], "ЧИНИТЬ", "пустой список падает"), (("2 | нарушен | обычно | так было | пустой список падает",), ["1/2"], "ЧИНИТЬ", "так было и до исправлений: пустой список падает"),
                                           (("2 | нарушен | редко | сломало исправление | пустой список падает",), ["2/2"], "ГОТОВО", ""), (("2 | проходит | запуском", "2 | нарушен | обычно | сломало исправление | пустой список падает"), ["1/2"], "ЧИНИТЬ", "пустой список падает"),
                                           (("2 | проходит | запуском",), ["2/2"], "ГОТОВО", ""), (("2 | не проверял | нет сети",), ["2/2"], "ГОТОВО", "судья не проверил 2")):
            with self.subTest(rows=rows):
                self.fix(0)
                run = self.start()
                (run / "scenarios.md").write_text("1. два числа\n2. пустой список\n", encoding="utf-8")
                self.call("review", run)
                self.fix(1)
                self.assertIn("Смотрит второй судья", self.call("close", run, "--scenarios", "2/2", "--fixed", "app.py::total"))
                self.assertIn("проходят 1", self.answered(run, "1 | проходит | запуском", *rows))
                said = self.call("close", run, "--scenarios", "2/2")
                self.assertTrue(said.startswith(verdict), said)
                self.assertIn(words, said)
                self.assertIn(f"сценарии {more[0]}", (run / "log.md").read_text(encoding="utf-8").splitlines()[-1])
                if verdict == "ГОТОВО":
                    continue
                self.assertIn('reject RUN --place "сценарий НОМЕР"', said)
                with self.subTest("the code has changed: he has not seen it"):
                    self.fix(2)
                    self.assertIn("ПОСЛЕДНИЙ ВЗГЛЯД", self.call("close", run, "--scenarios", "2/2", "--fixed", "app.py::total"))

    def test_a_scenario_may_stay_broken_only_with_a_reason(self):
        self.project(critical="да")
        self.put("new.py")
        run = self.start()
        self.call("review", run)
        self.fix(1)
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total")
        self.answered(run, "1 | нарушен | обычно | так было | пустой список падает")
        self.assertIn("ЧИНИТЬ", self.call("close", run, "--scenarios", "1/1"))
        for place in ("сценарий", "сценарий 1 (app.py, строка 2)", "сценарий 1 - 2 строки", "сценарии 1-3"):         # which one? A guess could excuse another one
            self.assertIn("только номера", self.call("reject", run, "--place", place, "--what", "пустой список", "--why", "так задумано", code=1))
        self.call("reject", run, "--place", "сценарии 11, 12, и 13", "--what", "x", "--why", "x")
        self.call("reject", run, "--place", "Сценарий 1", "--what", "пустой список", "--why", "так задумано")
        self.assertEqual(json.loads((run / "run.json").read_text(encoding="utf-8"))["left"], {"11": "x", "12": "x", "13": "x", "1": "так задумано"})
        self.assertEqual(json.loads((run.parents[1] / "rejected.json").read_text()), [])         # it is about this run, not about the project
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))
        self.assertIn("нарушен 1, так было и до исправлений: пустой список падает. Оставлен: так задумано", self.call("finish", run))

    def test_a_fix_that_has_broken_a_scenario_is_taken_back_or_there_is_a_reason(self):
        broken = "1 | нарушен | обычно | сломало исправление | пустой список падает"
        for way in ("a reason", "taken back", "taken back as a whole", "the owner wants to finish"):
            with self.subTest(way):
                self.root = self.box / f"work/{way.replace(' ', '-')}"
                self.root.mkdir()
                run = self.last()
                said = self.answered(run, broken)
                self.assertRegex(said, "Исправление сломало сценарий 1. .*снять исправление или оставить")
                self.assertIn("пустой список падает", self.call("finish", run, code=1))
                if way == "a reason":
                    self.call("reject", run, "--place", "сценарий 1", "--what", "пустой список", "--why", "без него хуже")
                    self.assertIn("Оставлен: без него хуже", self.call("finish", run))
                elif way == "taken back":
                    steps = self.call("diff", run, "--steps")     # the first fix stays, and only here one can see what it looked like
                    self.assertEqual(re.findall(r"(?m)^===|^[+-] .*", steps), ["===", "-    return sum(a)", "+    return sum(a) + 1", "===", "-    return sum(a) + 1", "+    return sum(a) + 2"])
                    self.assertEqual(re.findall(r"(?m)^===|^[+-] .*", self.call("diff", run)), ["-    return sum(a)", "+    return sum(a) + 2"])
                    self.fix(3)
                    self.assertIn("не видел: app.py", self.call("finish", run, code=1))
                    self.assertNotRegex(self.answered(run, "1 | проходит | запуском", options=("--urgent", "снято")), "Стало хуже|Исправление сломало")
                    self.assertIn("Сценарии для отчёта, по ответу второго судьи: проходят 1\n", self.call("finish", run))
                elif way == "taken back as a whole":              # as it was seen before the last fix, but by nobody who has answered for the scenarios
                    self.fix(1)
                    self.assertIn("Сценарии для отчёта: 1/1, и кроме тебя их никто не проходил", self.call("finish", run))
                else:
                    self.call("finish", run, "--unseen", "a test")

    def test_when_it_has_got_worse_the_former_code_comes_back(self):
        """And not when what the fix had repaired is broken again: whoever has taken it back has weighed that."""
        usual = lambda n, whose: f"{n} | нарушен | обычно | {whose} | падает"
        for n, (rows, worse) in enumerate((((usual(1, "сломало исправление"), usual(2, "сломало исправление")), True), ((usual(2, "сломало исправление"),), True), ((usual(1, "так было"), usual(2, "так было")), True), ((usual(2, "так было"),), False), ((usual(1, "сломало исправление"),), False))):
            with self.subTest(rows=rows):
                self.root = self.box / f"work/{n}"
                self.root.mkdir()
                run = self.last()
                self.answered(run, usual(1, "сломало исправление"))
                self.fix(3)
                self.put("test_app.py", "x = 3\n")
                self.call("prepare", run, "fixes", "--urgent", "снято", code=1)                # a new file is named first
                said = self.answered(run, *rows, options=("--urgent", "снято", "--seen"))
                self.assertEqual("Стало хуже" in said, worse, said)
                if worse:
                    names = shlex.split(re.search(r"undo RUN (.*?), чужие", said)[1])
                    self.assertEqual(sorted(names), ["app.py", "test_app.py"])
                    self.call("undo", run, *names)
                    self.assertIn("sum(a) + 2", (self.root / "app.py").read_text())
                    self.assertIn("нарушен 1, сломало исправление: падает", self.call("finish", run))

    def test_going_back_means_what_the_look_before_this_one_has_seen(self):
        """There may be two tries, and the first may have closed a leak. Meanwhile others work beside us, and a name may mean something to the shell."""
        broken, odd = "{} | нарушен | обычно | сломало исправление | падает", "a (b)/$id.py"
        self.env["GIT_CONFIG_GLOBAL"] = str(self.box / "gitconfig")
        self.git("config", "--global", "core.autocrlf", "true")
        run = self.last("--paths", "new.py", "app.py", "a (b)", more="- Закрыть от проверяющего: a (b)/closed.py\n", **{odd: "x = 1\r\n", "a (b)/closed.py": "x = 1\n", "other.py": "x = 1\n", "docs/plan.md": "x"})
        self.answered(run, broken.format(1))
        for n, rows in ((3, (1,)), (4, (1, 2))):
            self.fix(n)
            for name in (odd, "a (b)/closed.py", "other.py", "docs/plan.md"):
                self.put(name, f"x = {n}\r\n")
            with (self.root / "AGENTS.md").open("a", encoding="utf-8") as page:
                page.write(f"\nof somebody else {n}\n")          # a document that nobody has checked is not ours either
            said = self.answered(run, *map(broken.format, rows), options=("--urgent", "утечка"))
            self.assertEqual("Стало хуже" in said, n == 4, said)
        self.assertIn("Закрывал утечку или потерю данных — оставь", said)
        names = shlex.split(re.search(r"undo RUN (.*?), чужие", said)[1])
        self.assertEqual(sorted(names), [odd, "a (b)/closed.py", "app.py"])
        self.call("undo", run, *names)
        self.assertEqual([(self.root / name).read_bytes().split(b"\n", 1)[-1] or (self.root / name).read_bytes() for name in ("app.py", odd, "a (b)/closed.py", "other.py", "docs/plan.md")], [b"    return sum(a) + 3\n", b"x = 3\r\n", b"x = 3\r\n", b"x = 4\r\n", b"x = 4\r\n"])
        self.assertIn("нарушен 1, сломало исправление: падает. Оставлен: ", self.call("finish", run))

    def test_without_git_a_file_that_was_named_late_comes_back_too(self):
        self.env["GIT_CONFIG_GLOBAL"] = str(self.box / "gitconfig")
        self.git("config", "--global", "core.autocrlf", "true")
        self.put("AGENTS.md", PROFILE.format(critical="нет", more=""))
        self.put("app.py", "def total(a):\n    return sum(a)\n")
        self.put("util.py", "u = 1\n")
        run = self.start("--files", "app.py")
        self.call("review", run)
        for n in (1, 2):
            self.fix(n)
            self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total")
            self.answered(run, "1 | нарушен | обычно | сломало исправление | падает")
        self.call("snap", run, "app.py", "util.py")
        self.fix(3)
        self.put("util.py", "u = 3\n")
        self.call("prepare", run, "fixes", "--urgent", "снято", code=1)          # a new file is named first
        said = self.answered(run, *(f"{n} | нарушен | обычно | сломало исправление | падает" for n in (1, 2)), options=("--urgent", "снято", "--seen"))
        names = shlex.split(re.search(r"undo RUN (.*?), чужие", said)[1])
        self.assertEqual(sorted(names), ["app.py", "util.py"])
        self.call("undo", run, *names)
        self.assertEqual(((self.root / "app.py").read_bytes(), (self.root / "util.py").read_text()), (b"def total(a):\n    return sum(a) + 2\n", "u = 1\n"))

    def test_a_reason_holds_only_for_the_answers_it_was_given_for(self):
        """The next judge may call the same scenario broken in another case. And after the last try there is nothing left to take back."""
        broken, run = "1 | нарушен | обычно | сломало исправление | {}", self.last()
        self.answered(run, broken.format("пустой список"))
        self.call("reject", run, "--place", "сценарий 1", "--what", "пустой список", "--why", "без него хуже")
        for n, advice in ((3, True), (4, False)):
            self.fix(n)
            said = self.answered(run, broken.format(f"случай {n}"), options=("--urgent", "утечка"))
            self.assertIn(f"нарушен 1, сломало исправление: случай {n}", said)
            self.assertEqual("Исправление сломало сценарий 1" in said, advice, said)
            self.assertNotIn("без него хуже", self.call("finish", run, code=1 if advice else 0))          # as long as something can be done, something has to be
        self.assertNotIn("Сценарии", self.call("finish", run))    # the second time there is nothing left to compare them with: it is all in the log

    def test_an_answer_counts_once(self):
        """After a break in the conversation the same command may be given again."""
        run = self.last()
        self.answered(run, "1 | нарушен | обычно | сломало исправление | падает")
        self.assertIn("сначала prepare", self.call("reviewed", run, "fixes", "--findings", 1, code=1))
        self.assertIn("Взглядов после этого: 1.", self.call("status", run))

    def test_a_note_at_the_end_does_not_make_the_answers_void(self):
        """An old mistake is written down after the last look, and the code stays as the judge has seen it."""
        run = self.last()
        self.answered(run, "1 | нарушен | редко | сломало исправление | пустой список падает")
        self.put("docs/plan.md", "an old mistake\n")
        self.put("README.md", "how\n")
        self.assertIn("1 проходит, кроме редкого случая, сломало исправление: пустой список падает", self.call("finish", run))

    def test_a_judge_who_has_written_nothing_is_no_obstacle(self):
        run = self.last(**{".reviewer/scenarios.txt": "1 | нарушен | обычно | сломало исправление | so says the project\n"})
        self.assertNotIn("Сценарии", self.call("prepare", run, "fixes") and self.call("reviewed", run, "fixes", "--findings", 0))
        self.assertIn("1/1, и кроме тебя их никто не проходил", self.call("finish", run))

    def test_how_the_answers_are_read(self):
        """A judge is a model: he may put a line into a table, or answer in his own words. Nothing of that passes for "it works"."""
        module, box = script(), self.box / "run"
        (box / "copies/fixes/.reviewer").mkdir(parents=True)
        (box / "scenarios.md").write_text("1. a\n2) b\n  3. c\n4. d\n5. e\n6. f\n7. g\n8. h\n9. i\n10. j\n11. k\n12. l\n13. m\n14. n\n15. o\n16. p\n17. q\n18. r\n19. s\n")
        (box / module.ANSWERS.replace(".reviewer", "copies/fixes/.reviewer")).write_text("""```
НОМЕР | проходит | запуском
1 | проходит | запуском
| **2** | Нарушен | обычно | сломало исправление | «a | b» |
2 | нарушен | редко | так было | другое
3 | не проходит | обычно | сломало исправление | текст
4 | не проверял | нет сети
5 | проходит | запуском
5 | нарушен | редко | так было | пусто
Сценарий 6 | нарушен | обычно, так было | файл пуст
7 | проходит
9 | нарушен | сломало исправление | всегда падает
10 | нарушен | часто | падает
12 | нарушен | обычно | редкий символ ломает вывод, так было в первой версии
13 | нарушен | сломало исправление | редко используемый отчёт пуст
14 | нарушен | редкий случай | не сломало | обычный список пуст
15 | нарушен | обычно | сломало исправление | пусто, так было задумано
16 | нарушен | редко (нужен непривычный ввод) | так было: и раньше падало | пусто
17 | нарушен (редко) | так было — и раньше падало | пусто
18 | нарушен | обычно | так было | ссылка в письме — сломана
19 | нарушен | редко | сломало исправление | тариф выводится как «обычный»
```""", encoding="utf-8")
        said = module.answers(type("Run", (), {"path": box}), "fixes")
        self.assertEqual({n: (one["kind"], one["usual"], one["ours"], one["what"]) for n, one in said.items()}, {
            "1": ("проходит", False, False, "запуском"), "2": ("нарушен", True, True, "«a | b»; ещё редко, так было и до исправлений: другое"), "3": ("не проверял", False, False, "не проходит | текст"), "4": ("не проверял", False, False, "нет сети"), "5": ("нарушен", False, False, "пусто"),
            "6": ("нарушен", True, False, "обычно, так было | файл пуст"), "7": ("проходит", False, False, ""), "8": ("не проверял", False, False, "судья не ответил"),
            "9": ("нарушен", True, True, "всегда падает"), "10": ("нарушен", True, True, "часто | падает"), "11": ("не проверял", False, False, "судья не ответил"),
            "12": ("нарушен", True, False, "редкий символ ломает вывод, так было в первой версии"), "13": ("нарушен", True, True, "редко используемый отчёт пуст"), "14": ("нарушен", False, False, "редкий случай | не сломало | обычный список пуст"), "15": ("нарушен", True, True, "пусто, так было задумано"),
            "16": ("нарушен", False, False, "редко (нужен непривычный ввод) | так было: и раньше падало | пусто"), "17": ("нарушен", False, False, "так было — и раньше падало | пусто"),
            "18": ("нарушен", True, False, "ссылка в письме — сломана"), "19": ("нарушен", False, True, "тариф выводится как «обычный»")})          # what he has not marked is taken for the worse
        page = (SCRIPT.parents[1] / "prompts/judge-fixes.md").read_text(encoding="utf-8")
        self.assertIn(f"`{module.ANSWERS}`", page)                # he is told the same place and the same words
        self.assertEqual(re.findall(r"(?m)^НОМЕР \| ([^|\n]+) \| (.+)$", page), [("проходит", "запуском или чтением"), ("нарушен", "обычно или редко | сломало исправление или так было | что происходит"), ("не проверял", "что помешало")])
        self.assertEqual({*module.KINDS}, {"проходит", "нарушен", "не проверял"})
        self.assertIn("пронумерованных строк", (SCRIPT.parents[1] / "stages/1-review.md").read_text(encoding="utf-8"))

    def early(self, *options):
        """A run with a first fix that is ready while the full check still goes on."""
        self.project()
        self.put(f"new{len(options)}.py", "x = 1\n" * 120)
        run = self.start(*options)
        self.assertIn("Путь: полный", self.said)
        self.call("review", run)
        self.fix(1)
        return run

    def closed(self, run, said, *fixed, code=0):
        return self.call("close", run, "--scenarios", said, *(("--fixed", *fixed) if fixed else ()), code=code)

    def test_the_first_fixes_may_be_looked_at_while_the_author_still_checks_them(self):
        run = self.early()
        self.assertIn("ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ", self.closed(run, "позже", "app.py::total"))
        self.assertIn("круг 1: сценарии без чисел, полная проверка не закончена", (run / "log.md").read_text(encoding="utf-8"))
        self.assertIn("stages/3-fix.md", self.call("status", run))          # what to do meanwhile is said there
        self.assertIn("ещё не было ревью", self.closed(run, "1/1", code=1))
        self.assertIn("проходят 1", self.answered(run, "1 | проходит | запуском"))
        self.assertIn("чем кончилась полная проверка", self.call("finish", run, code=1))
        self.assertIn("назови числа", self.closed(run, "позже", code=1))
        self.assertIn("ГОТОВО", self.closed(run, "1/1"))
        self.assertIn("проходят 1", self.call("finish", run))
        with self.subTest("the owner wants to finish before that"):
            self.root = self.box / "work/early"
            self.root.mkdir()
            run = self.early()
            self.closed(run, "позже", "app.py::total")
            self.assertIn("отчёта: без чисел, полная проверка не закончена", self.call("finish", run, "--unseen", "велели закончить"))

    def test_what_the_author_has_found_meanwhile_is_shown_to_a_new_judge(self):
        """The former may have answered already. What only the last look sees is not fixed any more."""
        run = self.early()
        self.closed(run, "позже", "app.py::total")
        self.answered(run, "1 | проходит | запуском")
        self.call("prepare", run, "judge")                        # who sorts what he has found is shown the same fixes
        self.fix(2)
        self.call("prepare", run, "fixes2")
        self.assertIn("-    return sum(a) + 1\n+    return sum(a) + 2", self.git("diff", "HEAD~1", "HEAD", cwd=run / "copies/fixes2"))
        self.assertIn("return sum(a)\n", self.git("show", "HEAD~2:app.py", cwd=run / "copies/fixes2"))
        self.call("reviewed", run, "fixes2", "--findings", 1)
        self.fix(3)
        self.assertIn("назови числа", self.closed(run, "позже", "app.py::total", code=1))
        self.assertIn("ПОСЛЕДНИЙ ВЗГЛЯД", self.closed(run, "1/1", "app.py::total"))
        self.assertIn("-    return sum(a) + 2\n+    return sum(a) + 3", self.look(run))
        self.call("finish", run)

    def test_nobody_looks_again_at_what_a_new_judge_has_seen(self):
        """He was called after the former had answered. In a loop the other look belongs to the same round, and what was fixed before it still opens the next one."""
        for n, order in enumerate((("fixes", "fixes2"), ("fixes2", "fixes"))):
            with self.subTest(order=order):
                self.root = self.box / f"work/{n}"
                self.root.mkdir()
                run = self.early()
                self.closed(run, "позже", "app.py::total")
                self.call("prepare", run, "fixes")
                self.fix(2)
                self.call("prepare", run, "fixes2")
                for name in order:                                # he may have answered before the new one, but is written down after him
                    self.call("reviewed", run, name, "--findings", 0)
                self.assertIn("ГОТОВО", self.closed(run, "1/1", "app.py::total"))
                if n == 0:                                        # by the places that are kept a file of others becomes ours
                    self.assertEqual(json.loads((run / "run.json").read_text(encoding="utf-8"))["rounds"][-1]["fixed"], ["app.py::total"])
                self.call("finish", run)
        with self.subTest("who has only sorted the findings is no judge of the fixes"):
            self.root = self.box / "work/judge"
            self.root.mkdir()
            run = self.early()
            for answer in ("ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ", "ПОСЛЕДНИЙ ВЗГЛЯД"):
                self.call("prepare", run, "judge")
                self.call("reviewed", run, "judge", "--findings", 0)
                self.assertIn(answer, self.closed(run, "1/1", "app.py::total"))
                if answer == "ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ":
                    self.answered(run, "1 | проходит | запуском")
                    self.fix(2)
        run = self.early("--loop")
        self.call("prepare", run, "opus")
        self.call("reviewed", run, "opus", "--findings", 0)
        self.assertIn("--fixed пуст", self.closed(run, "1/1", code=1))
        self.assertIn("ЕЩЁ КРУГ", self.closed(run, "1/1", "app.py::total"))

    def test_what_is_fixed_after_a_new_judge_needs_a_look(self):
        """Whatever it is: a document that no builder reads, a file that somebody else had changed before, or one that no judge may see."""
        for name, answer in (("README.md", "ПОСЛЕДНИЙ ВЗГЛЯД"), ("other.py", "ПОСЛЕДНИЙ ВЗГЛЯД"), ("hidden.py", "Их никто не смотрел")):
            with self.subTest(name):
                self.root = self.box / "work" / name
                self.root.mkdir()
                self.project(more="- Закрыть от проверяющего: hidden.py\n", **{one: "x = 1\n" for one in ("README.md", "other.py", "hidden.py")})
                self.put("other.py", "x = 2\n")
                self.put("new.py", "x = 1\n" * 120)
                run = self.start("--paths", "new.py", "app.py")
                self.call("review", run)
                self.fix(1)
                self.closed(run, "позже", "app.py::total")
                self.answered(run, "1 | проходит | запуском")
                self.fix(2)
                self.call("prepare", run, "fixes2")
                self.call("reviewed", run, "fixes2", "--findings", 1)
                self.put(name, "x = 3\n")
                self.assertIn(answer, self.closed(run, "1/1", "app.py::total", f"{name}::x"))

    def test_the_numbers_may_not_wait_where_nobody_looks_at_the_fixes_next(self):
        run = self.early("--loop")
        self.assertIn("назови числа", self.closed(run, "позже", "app.py::total", code=1))
        self.assertIn("ЕЩЁ КРУГ", self.closed(run, "1/1", "app.py::total"))
        with self.subTest("a scenario has failed already"):
            self.root = self.box / "work/failed"
            self.root.mkdir()
            run = self.early()
            self.assertIn("ЧИНИТЬ", self.closed(run, "0/1", "app.py::total"))
            self.assertIn("назови числа", self.closed(run, "позже", "app.py::total", code=1))
        with self.subTest("only what is closed from the reviewer"):
            self.root = self.box / "work/closed"
            self.root.mkdir()
            self.project(more="- Закрыть от проверяющего: hidden.py\n", **{"hidden.py": "x = 1\n"})
            self.put("new.py", "x = 1\n" * 120)
            run = self.start()
            self.call("review", run)
            self.put("hidden.py", "x = 2\n")
            self.assertIn("назови числа", self.closed(run, "позже", "hidden.py", code=1))

    def test_only_the_judge_of_the_fixes_of_a_single_check_is_given_a_limit(self):
        """All that long judges have seen late and that was worth fixing they have seen in loops."""
        for form, limited in (((), True), (("--loop",), False)):
            with self.subTest(form=form):
                run = self.early(*form)
                for name in ("fixes", "judge", "plan", "opus"):
                    self.call("prepare", run, name)
                    text = (run / f"task-{name}.md").read_text(encoding="utf-8")
                    self.assertEqual("15 минут" in text, limited and name == "fixes", name)
                    self.assertNotIn("{deadline}", text)

    def test_once_looks_at_the_last_fixes_too(self):
        run = self.last()
        self.assertIn("Круги закончены", self.call("review", run, code=1))
        self.assertIn("не видел: app.py", self.call("finish", run, code=1))
        self.assertIn("Круги закончены: ПОСЛЕДНИЙ ВЗГЛЯД. Взглядов после этого: 0.", self.call("status", run))
        diff = self.look(run)
        self.assertIn("Взглядов после этого: 1.", self.call("status", run))
        for part in ("-    return sum(a) + 1", "+    return sum(a) + 2"):
            self.assertIn(part, diff)
        self.call("finish", run)
        self.assertIn("последний взгляд, проверял fixes: находок 1", (run / "log.md").read_text(encoding="utf-8"))

    def test_after_the_last_look_only_a_leak_is_fixed_and_shown_again(self):
        run = self.last()
        self.look(run)
        for n in (3, 4):
            self.fix(n)
            self.assertIn("не видел: app.py", self.call("finish", run, code=1))
            self.assertIn("--urgent", self.call("prepare", run, "fixes", code=1))
            diff = self.look(run, "--urgent", f"ключ уходит наружу, {n}")
            self.assertIn(f"-    return sum(a) + {n - 1}", diff)              # only what is new
            self.assertIn(f"+    return sum(a) + {n}", diff)
            self.assertIn(f"ключ уходит наружу, {n}", (run / "log.md").read_text(encoding="utf-8"))
        self.fix(5)
        self.assertIn("чинили уже 2 раза", self.call("prepare", run, "fixes", "--urgent", "опять", code=1))
        self.assertNotIn("опять", (run / "log.md").read_text(encoding="utf-8"))
        self.fix(4)                                               # as it was seen
        self.call("finish", run)

    def test_what_somebody_has_seen_may_come_back(self):
        run = self.last()
        self.look(run)
        self.fix(1)                                               # the last fix was worse than none: as the first look has seen it
        self.assertIn("удалены", self.call("finish", run))
        self.assertIn("удалены", self.call("finish", run))        # once more does no harm

    def test_half_of_what_was_seen_is_a_new_state(self):
        run = self.last()
        self.put("app.py", "from helper import total\n")
        self.put("helper.py", "def total(a):\n    return sum(a)\n")
        self.call("prepare", run, "fixes", code=1)                # the new file has not been named yet
        self.look(run, "--seen")
        (self.root / "helper.py").unlink()                        # as it was at the first look, but not with this app.py
        self.assertIn("не видел: helper.py.", self.call("finish", run, code=1))
        self.fix(2)
        self.assertIn("не видел: app.py, helper.py.", self.call("finish", run, code=1))        # nobody has seen the second fix
        self.fix(1)
        self.call("finish", run)

    def test_notes_and_closed_files_need_no_last_look_and_tests_do(self):
        run = self.last()
        self.look(run)
        self.put("README.md", "how it works now\n")
        self.put("docs/plan.md", "an old mistake\n")
        self.put(".env", "A=1\n")
        self.put("tests/test_app.py", "import app\n")
        self.assertIn("не видел: tests/test_app.py.", self.call("finish", run, code=1))
        self.assertIn("удалены", self.call("finish", run, "--unseen", "чужая правка"))
        self.assertIn("Никто не видел: tests/test_app.py. Причина: чужая правка", (run / "log.md").read_text(encoding="utf-8"))

    def test_what_others_change_at_the_end_is_not_ours(self):
        self.project(**{"other.py": "a = 1\n", "near.py": "b = 1\n"})
        self.put("other.py", "a = 1.5\n")                         # somebody else is at work here already
        self.put("mine.py")
        run = self.start("--paths", "mine.py")
        self.call("review", run)
        self.put("near.py", "b = 2\n")                            # ours too: the fix went there
        self.call("close", run, "--scenarios", "1/1", "--fixed", "near.py::b")
        self.call("review", run)
        self.put("other.py", "a = 2\n")
        self.call("finish", run, "--unseen", "", code=0)
        run = self.start("--paths", "mine.py")
        self.call("review", run)
        self.put("near.py", "b = 3\n")
        self.put("other.py", "a = 3\n")
        self.call("close", run, "--scenarios", "1/1", "--fixed", "near.py::b")
        self.assertIn("не видел: near.py.", self.call("finish", run, code=1))

    def test_an_edit_in_a_test_that_was_changed_before_is_looked_at(self):
        self.project(**{"tests/test_app.py": "import app\n"})
        self.put("tests/test_app.py", "import app\napp.x\n")      # by somebody before the run
        self.put("mine.py")
        run = self.start("--loop", "--paths", "mine.py")
        self.call("review", run)
        self.put("tests/test_app.py", "import app\napp.y\n")
        self.assertIn("не видел: tests/test_app.py.", self.call("close", run, "--scenarios", "1/1"))
        self.look(run)
        self.call("finish", run)

    def test_what_we_add_before_the_first_look_is_ours(self):
        self.project()
        self.put("mine.py")
        run = self.start("--loop", "--paths", "mine.py")
        self.put("tests/test_mine.py", "import mine\n")
        self.call("review", run, code=1)                          # it has not been named yet
        self.call("review", run, "--seen")
        self.put("tests/test_mine.py", "import mine\nmine.x\n")
        self.assertIn("не видел: tests/test_mine.py.", self.call("close", run, "--scenarios", "1/1"))

    def test_a_test_added_at_the_end_is_looked_at(self):
        self.project()
        self.put("new.py")
        for paths in ((), ("--paths", "new.py")):                  # nobody names the test of a fix that is still to come
            with self.subTest(paths=paths):
                run = self.start("--loop", *paths)
                self.call("review", run)
                self.put("tests/test_app.py", "import app\n")
                self.assertIn("ПОСЛЕДНИЙ ВЗГЛЯД: существенного больше нет", self.call("close", run, "--scenarios", "1/1"))
                self.assertIn("+import app", self.look(run))
                self.call("finish", run)
                (self.root / "tests/test_app.py").unlink()

    def test_a_file_the_fixes_have_reached_is_ours(self):
        self.project(**{"store.py": "a = 1\n"})
        self.put("app.py", "x = 1\n")
        run = self.start("--paths", "app.py")
        self.call("review", run)
        self.fix(1)
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total")
        self.call("review", run)
        self.fix(2)
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total")
        self.look(run)
        self.put("store.py", "a = 2\n")
        self.assertIn("не видел: store.py.", self.call("finish", run, code=1))

    def test_after_a_stop_the_last_fixes_are_looked_at(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        for n in (1, 2, 3):
            self.call("review", run)
            self.fix(n)
            said = self.call("close", run, "--scenarios", "2/2", "--fixed", f"app.py::part{n}")
        self.assertIn("СТОП", said)
        self.assertIn("не видел: app.py", self.call("finish", run, code=1))
        self.assertIn("+    return sum(a) + 3", self.look(run))
        self.call("finish", run)

    def test_a_run_that_is_given_up_can_be_finished(self):
        self.project()
        self.put("new.py")
        self.call("finish", self.start())                         # nobody has looked yet, so nothing is promised
        run = self.start()
        self.call("prepare", run, "opus")                         # not Codex: on Windows a program that has just been stopped still holds the folder
        self.call("reviewed", run, "opus", "--findings", 0)
        shutil.move(self.root, self.box / "gone")                 # the worktree of the task has been removed
        (self.box / "elsewhere").mkdir()
        self.assertIn("удалены", self.call("finish", run, cwd=self.box / "elsewhere"))

    def test_a_run_of_the_former_version_gets_its_last_look(self):
        run = self.last()
        data = json.loads((run / "run.json").read_text(encoding="utf-8"))
        data["rounds"][-1]["verdict"] = "ГОТОВО"
        for name in ("open", "text"):
            del data[name]
        (run / "run.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("не видел: app.py", self.call("finish", run, code=1))
        self.look(run)
        self.call("finish", run)

    def test_failing_scenarios_send_back_twice_and_then_stop(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        for n in (1, 2):
            self.fix(n)
            self.assertIn("ЧИНИТЬ", self.call("close", run, "--scenarios", "1/2", "--fixed", "app.py::total"))
        self.assertIn("СТОП", self.call("close", run, "--scenarios", "1/2", "--fixed", "app.py::total"))

    def test_places_are_remembered_between_the_attempts(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.fix(1)
        self.assertIn("ЧИНИТЬ", self.call("close", run, "--scenarios", "1/2", "--fixed", "app.py::total"))
        self.assertIn("ЧИНИТЬ", self.call("close", run, "--scenarios", "1/2"))      # nothing new was fixed, nothing new to name
        self.fix(2)
        self.assertIn("--fixed пуст", self.call("close", run, "--scenarios", "2/2", code=1))
        self.assertIn("СТОП: в третий раз чинится одно и то же место: app.py::total", self.call("close", run, "--scenarios", "2/2", "--fixed", "app.py::total", "app.py::total"))

    def test_a_change_of_settings_is_a_change(self):
        for name in ("package.json", "requirements.txt", "poetry.lock"):
            with self.subTest(name=name):
                self.setUp()
                self.project(**{name: "a\n"})
                self.put("new.py")
                run = self.start("--loop")
                self.call("review", run)
                self.put(name, "b\n")
                self.assertIn(name, self.call("close", run, "--scenarios", "1/1", code=1))
                self.put(name, "a\n")
                self.put("notes.md", "a ticket\n")
                self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))

    def test_a_fix_nobody_may_see_is_not_called_reviewed(self):
        self.project(**{".gitignore": "local.py\n"})
        self.put("local.py")
        self.put("new.py")
        for name in ("local.py", ".env"):
            run = self.start("--loop")
            self.call("review", run)
            self.put(name, "y = 2\n")
            said = self.call("close", run, "--scenarios", "1/1", "--fixed", f"{name}::y")
            self.assertIn("ГОТОВО", said)
            self.assertIn("никто не смотрел", said)

    def test_a_round_with_nothing_left_to_see_can_be_closed(self):
        for form in (["--loop"], []):
            with self.subTest(form=form):
                self.setUp()
                self.project()
                self.put("new.py")
                run = self.start(*form)
                self.call("review", run)
                self.put("local.json", "{}\n")
                self.assertNotIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1", "--fixed", "local.json::x"))
                self.assertIn("ещё не было ревью", self.call("close", run, "--scenarios", "1/1", code=1))
                self.assertIn("Закрой круг", self.call("review", run, "--hide", "local.json", code=1))
                self.assertIn("никто не смотрел", self.call("close", run, "--scenarios", "1/1"))
                self.assertEqual([r["fixed"] for r in json.loads((run / "run.json").read_text())["rounds"]], [["local.json::x"]])      # counted once

    def test_a_verdict_is_final(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        said = [self.call("close", run, "--scenarios", "0/1").split(":")[0] for _ in range(3)]
        self.assertEqual(said, ["ЧИНИТЬ", "ЧИНИТЬ", "СТОП"])
        self.assertIn("Круги закончены", self.call("close", run, "--scenarios", "0/1", code=1))

    def test_going_back_to_a_round_keeps_its_attempts(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.call("snap", run)
        for _ in range(2):
            self.assertIn("ЧИНИТЬ", self.call("close", run, "--scenarios", "0/1"))
        self.put("app.py", "y = 1\n")
        self.assertIn("ЕЩЁ КРУГ", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::y"))
        self.call("undo", run, "app.py")
        self.assertIn("Закрой круг", self.call("review", run, code=1))
        self.assertIn("СТОП", self.call("close", run, "--scenarios", "0/1"))

    def test_what_was_tried_belongs_to_one_round(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.put("app.py", "y = 1\n")
        self.assertIn("ЧИНИТЬ", self.call("close", run, "--scenarios", "0/1", "--fixed", "app.py::y"))
        self.put("app.py", "y = 2\n")
        self.assertIn("ЕЩЁ КРУГ", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::y"))
        self.call("review", run)                                   # a new round begins with nothing tried and with all its attempts
        for verdict in ("ЧИНИТЬ", "ЧИНИТЬ", "СТОП"):
            self.assertIn(verdict, self.call("close", run, "--scenarios", "0/1"))
        self.assertEqual([r["fixed"] for r in json.loads((run / "run.json").read_text())["rounds"]], [["app.py::y", "app.py::y"], []])

    def test_one_fix_taken_back_and_one_hidden(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.call("snap", run)
        self.put("app.py", "y = 1\n")
        self.put("local.json", "{}\n")
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::y", "local.json::x")
        self.call("undo", run, "app.py")
        self.assertIn("Закрой круг", self.call("review", run, "--hide", "local.json", code=1))
        self.assertIn("никто не смотрел", self.call("close", run, "--scenarios", "1/1"))
        self.assertEqual(json.loads((run / "run.json").read_text())["rounds"][0]["fixed"], ["local.json::x"])

    def test_the_wrong_name_of_a_fix_does_not_end_the_loop(self):
        self.project(**{"other.py": "z = 1\n"})
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.put("app.py", "y = 1\n")
        self.assertIn("app.py", self.call("close", run, "--scenarios", "1/1", "--fixed", "other.py::z", code=1))
        self.assertIn("ЕЩЁ КРУГ", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::y"))

    def test_fixes_in_a_marked_file_count(self):
        self.project()
        self.git("update-index", "--skip-worktree", "app.py")
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        for n, (scenarios, verdict) in enumerate((("0/1", "ЧИНИТЬ"), ("0/1", "ЧИНИТЬ"), ("1/1", "СТОП"))):
            self.put("app.py", f"y = {n}\n")
            self.assertIn(verdict, self.call("close", run, "--scenarios", scenarios, "--fixed", "app.py::y"))

    def test_a_fix_that_was_taken_back_is_no_fix(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.call("snap", run)
        self.put("app.py", "broken\n")
        self.assertIn("ЕЩЁ КРУГ", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total"))
        self.call("undo", run, "app.py")
        self.assertIn("Закрой круг", self.call("review", run, code=1))
        self.assertIn("чинить больше нечего", self.call("close", run, "--scenarios", "1/1"))
        run = self.start("--loop")
        self.call("review", run)
        self.put("extra.py")
        self.call("close", run, "--scenarios", "0/1", "--fixed", "extra.py::x", ".env::KEY")
        (self.root / "extra.py").unlink()
        said = self.call("close", run, "--scenarios", "1/1")       # one was taken back, the other is out of our sight
        self.assertIn("никто не смотрел", said)
        self.assertEqual(json.loads((run / "run.json").read_text())["rounds"][0]["fixed"], [".env::KEY"])

    def test_fixed_places_may_be_named_in_two_goes(self):
        self.project(**{"b.py": "1\n"})
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.put("app.py", "x = 2\n")
        self.put("b.py", "2\n")
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total", "--fixed", "b.py::b")
        self.assertEqual(json.loads((run / "run.json").read_text())["rounds"][0]["fixed"], ["app.py::total", "b.py::b"])

    def test_hidden_fixes_do_not_escape_the_limits(self):
        self.project(**{"auth.json": "{}\n"})
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.put("auth.json", "{1}\n")
        self.assertIn("СТОП", self.call("close", run, "--scenarios", "1/1", "--fixed", *["auth.json::x"] * 3))

    def test_a_copy_of_an_old_round_is_no_review_of_the_next(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("prepare", run, "judge")
        self.call("review", run)
        self.fix(1)
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total")
        self.assertIn("не было", self.call("reviewed", run, "judge", "--findings", 0, code=1))

    def test_critical_loop_needs_two_reviewers_who_see_the_same(self):
        self.project(critical="да")
        self.put("new.py", "fresh = 1\n")
        run = self.start("--loop")
        self.plan(sleep=1.5)
        slow = subprocess.Popen([sys.executable, str(SCRIPT), "review", str(run)], cwd=self.root, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(0.7)
        self.call("prepare", run, "opus")
        self.assertIn("fresh = 1", self.git("diff", "HEAD~1", "HEAD", cwd=run / "copies/opus"))
        slow.communicate()
        self.assertEqual(slow.returncode, 0)
        self.assertIn("свежий Opus", self.call("close", run, "--scenarios", "1/1", code=1))
        self.call("reviewed", run, "opus", "--findings", 0)
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))

    def test_critical_loop_without_codex(self):
        self.project(critical="да")
        self.put("new.py")
        run = self.start("--loop")
        self.plan(commands=0)
        self.call("review", run, code=3)                          # it has got its copy, but there was no review
        for name in ("opus", "opus", "codex", "judge", "plan", "fixes", "claude"):          # the same one twice is still one, and a judge does not look at the whole change
            if name != "codex":
                self.call("prepare", run, name)
            self.call("reviewed", run, name, "--findings", 0)
            if name != "claude":
                self.assertRegex(self.call("close", run, "--scenarios", "1/1", code=1), "нужны два взгляда.*opus.*claude")
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))

    def test_a_judge_is_no_review_of_a_critical_loop(self):
        """He sees the fixes or the reasons. In the first round and in the later ones the whole change is looked at by Codex or by the one in its place."""
        self.project(critical="да")
        self.put("new.py")
        run = self.start("--loop")
        self.env["RECHECK_MODEL"] = "gpt-5.4"                     # only for this command: a review stays a review whatever model is set later
        self.call("review", run)
        del self.env["RECHECK_MODEL"]
        self.judged(run)
        self.assertRegex(self.call("close", run, "--scenarios", "1/1", code=1), "кроме Codex смотрит и свежий Opus")
        self.call("prepare", run, "opus")
        self.call("reviewed", run, "opus", "--findings", 0)
        self.fix(1)
        self.assertIn("ЕЩЁ КРУГ", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total"))
        self.judged(run)
        self.assertRegex(self.call("close", run, "--scenarios", "1/1", code=1), "ещё не было ревью.*judge")
        self.call("review", run)
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))

    def judged(self, run):
        self.call("prepare", run, "judge")
        self.call("reviewed", run, "judge", "--findings", 0)

    def test_rules_of_the_decision(self):
        module = script()
        loop = lambda *rounds, size=50, attempts=0, mode="loop": {"mode": mode, "size": size, "short": True, "attempts": attempts, "rounds": [{"fixed": list(r)} for r in rounds]}
        for data, fixed, passed, grown, verdict in (
                (loop(), [], 5, 0, "ГОТОВО"), (loop(), ["a"], 5, 10, "ЕЩЁ КРУГ"), (loop(), [], 4, 0, "ЧИНИТЬ"), (loop(attempts=2), ["a"], 4, 0, "СТОП"),
                (loop(["a"]), ["a", "a"], 5, 10, "СТОП"), (loop(["a"]), ["a", "b"], 5, 10, "ЕЩЁ КРУГ"), (loop(["a"], ["b"]), ["c"], 5, 10, "СТОП"), (loop(["a"], ["b"]), [], 5, 10, "ГОТОВО"),
                (loop(), ["a"], 5, 101, "СТОП"), (loop(size=300), ["a"], 5, 299, "ЕЩЁ КРУГ"), (loop(size=5), ["a"], 5, 100, "ЕЩЁ КРУГ"),
                (loop(mode="once"), ["a"], 5, 500, "ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ"), (loop(["a"], mode="once"), ["a"], 5, 500, "ПОСЛЕДНИЙ ВЗГЛЯД"), (loop(mode="once"), [], 5, 0, "ГОТОВО")):
            with self.subTest(rounds=data["rounds"], fixed=fixed, passed=passed, grown=grown):
                self.assertEqual(module.decide(data, fixed, passed, 5, grown)[0], verdict)


class Texts(Case):
    def build(self, run, findings=1):
        """The builder reads: his copy and his task."""
        self.call("prepare", run, "builder")
        diff = self.git("diff", "HEAD~1", "HEAD", cwd=run / "copies/builder")
        self.call("reviewed", run, "builder", "--findings", findings)
        return diff, (run / "task-builder.md").read_text(encoding="utf-8")

    def test_a_text_is_read_by_a_builder_and_not_by_codex(self):
        self.project(**{"docs/spec.md": "old rule\n"})
        self.put("docs/spec.md", "new rule\n")
        run = self.start()
        self.assertIn("Путь: текст", self.said)
        self.assertIn("prepare RUN builder", self.call("review", run, code=1))
        diff, task = self.build(run)
        self.assertIn("+new rule", diff)
        self.assertIn("начнёшь действовать по этому тексту", task)
        self.assertIn("Посчитай сумму", task)
        self.assertIn("личный бот, один человек", task)
        for word in ("{request}", "{where}", "{scope}", "пропадёт запись", "Критичный", "сумма двух чисел"):
            self.assertNotIn(word, task)
        self.put("docs/spec.md", "better rule\n")
        self.assertIn("ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ: их ещё никто не видел. Смотрит второй судья", self.call("close", run, "--scenarios", "1/1", "--fixed", "docs/spec.md::rule"))
        self.assertIn("builder", self.call("review", run, code=1))
        self.assertEqual(list(self.fake.glob("seen-*")), [])

    def test_codex_reads_a_text_once_and_never_alone(self):
        self.project()
        self.put("docs/spec.md", "rule\n")
        run = self.start("--loop")
        self.call("review", run)
        self.assertIn("начнёшь действовать по этому тексту", self.seen()["task"])
        self.assertIn("строитель", self.call("close", run, "--scenarios", "1/1", code=1))
        self.build(run)
        self.put("docs/spec.md", "better rule\n")
        self.assertIn("ЕЩЁ КРУГ: исправления ещё никто не видел: prepare RUN builder", self.call("close", run, "--scenarios", "1/1", "--fixed", "docs/spec.md::rule"))
        self.assertIn("один раз", self.call("review", run, code=1))
        diff, task = self.build(run, 0)
        self.assertIn("-rule\n+better rule", diff)
        self.assertIn("только об ошибках, которые внесло само изменение", task)
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))
        self.assertIn("Сценарии для отчёта: 1/1\n", self.call("finish", run))            # a builder has gone through the text, so nobody says that the author was the only one

    def test_small_edits_of_a_text_open_no_round_but_are_looked_at(self):
        self.project()
        self.put("docs/spec.md", "rule\n")
        run = self.start("--loop")
        self.build(run)
        self.put("docs/spec.md", "rule, said better\n")
        self.assertIn("ПОСЛЕДНИЙ ВЗГЛЯД: существенного больше нет, но этих правок никто, кроме тебя, не видел: docs/spec.md.", self.call("close", run, "--scenarios", "1/1"))
        self.assertIn("docs/spec.md", self.call("finish", run, code=1))
        self.call("prepare", run, "fixes")
        self.call("reviewed", run, "fixes", "--findings", 0)
        self.call("finish", run)

    def test_a_text_that_leads_to_a_fix_in_code_goes_on_as_code(self):
        self.project()
        self.put("docs/spec.md", "rule\n")
        run = self.start("--loop")
        self.build(run)
        self.put("app.py", "x = 1\n")
        self.assertIn("ЧИНИТЬ", self.call("close", run, "--scenarios", "0/1", "--fixed", "app.py::x"))
        self.assertIn("ЕЩЁ КРУГ: исправления ещё никто не видел: review", self.call("close", run, "--scenarios", "1/1"))
        self.call("review", run)
        self.assertIn("Проведи независимое ревью кода", self.seen()["task"])
        self.assertIn("путь полный", self.call("status", run))

    def test_every_kind_of_document_may_get_a_small_edit(self):
        for name in ("a.md", "a.markdown", "a.rst", "a.adoc"):
            with self.subTest(name=name):
                self.setUp()
                self.project()
                self.put(name, "rule\n")
                run = self.start("--loop")
                self.assertIn("Изменение: 0 строк кода", self.said)
                self.build(run)
                self.put(name, "rule, said better\n")
                self.assertIn(f"не видел: {name}.", self.call("close", run, "--scenarios", "1/1"))

    def test_an_edit_next_to_the_text_is_looked_at_too(self):
        self.project(**{"docs/near.md": "old\n", "other.py": "a = 1\n", "docs/records.md": "why\n"})
        self.put("other.py", "a = 1.5\n")                         # somebody else is at work in the same folder
        self.put("docs/spec.md", "rule\n")
        run = self.start("--loop", "--paths", "docs/spec.md")
        self.build(run)
        self.put("docs/near.md", "it says the same now\n")
        self.put("docs/fresh.md", "a part of the spec\n")
        self.put("docs/records.md", "another why\n")
        self.assertIn("не видел: docs/fresh.md, docs/near.md.", self.call("close", run, "--scenarios", "1/1"))
        self.put("other.py", "a = 2\n")
        self.assertIn("не видел: docs/fresh.md, docs/near.md.", self.call("finish", run, code=1))

    def test_what_no_reviewer_is_shown_needs_no_look(self):       # it could not be shown, so the run would never end
        self.project(more="\n## Записи\n\n- Решение. why\n")
        self.put("docs/spec.md", "rule\n")
        run = self.start("--loop")
        self.build(run)
        agents = (self.root / "AGENTS.md").read_text(encoding="utf-8")
        self.put("AGENTS.md", agents.replace("why", "another why"))
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))
        self.put("AGENTS.md", agents.replace("why", "one more why"))
        self.call("finish", run)

    def test_an_edit_in_a_document_that_was_changed_before_is_looked_at(self):
        self.project(**{"docs/near.md": "old\n"})
        self.put("docs/near.md", "changed by somebody before the run\n")
        self.put("docs/spec.md", "rule\n")
        run = self.start("--loop", "--paths", "docs/spec.md")
        self.build(run)
        self.put("docs/near.md", "it says the same now\n")
        self.assertIn("не видел: docs/near.md.", self.call("close", run, "--scenarios", "1/1"))

    def test_an_old_mistake_may_be_written_down_at_the_end(self):
        self.project(**{"TODO.md": "tasks\n", "docs/near.md": "old\n"})
        self.put("docs/spec.md", "rule\n")
        run = self.start("--loop")
        self.build(run)
        self.put("docs/near.md", "it says the same now\n")
        self.assertIn("не видел: docs/near.md.", self.call("close", run, "--scenarios", "1/1"))
        self.call("prepare", run, "fixes")
        self.call("reviewed", run, "fixes", "--findings", 0)
        self.put("TODO.md", "tasks\nan old mistake\n")
        for name in ("docs/spec.md", "docs/near.md"):             # what has been checked stays as it was seen
            was = (self.root / name).read_text(encoding="utf-8")
            self.put(name, was + "an old mistake\n")
            self.assertIn(f"не видел: {name}.", self.call("finish", run, code=1))
            self.put(name, was)
        self.call("finish", run)

    def test_a_builder_is_no_review_of_code(self):
        self.project(critical="да")
        self.put("app.py", "x = 1\n")
        self.put("stages/one.md", "do it\n")
        run = self.start("--loop")
        self.build(run)
        self.assertIn("ещё не было ревью", self.call("close", run, "--scenarios", "1/1", code=1))
        self.call("review", run)
        self.assertIn("свежий Opus", self.call("close", run, "--scenarios", "1/1", code=1))
        self.call("prepare", run, "opus")
        self.call("reviewed", run, "opus", "--findings", 0)
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))

    def test_a_builder_may_read_the_texts_of_a_change_in_code(self):
        self.project(**{"README.md": "how\n"})
        self.put("app.py", "x = 1\n")
        self.put("stages/one.md", "do it\n")
        run = self.start()
        self.assertNotIn("Путь: текст", self.said)
        self.call("review", run)
        self.put("README.md", "how, in other words\n")
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))
        run = self.start()
        self.call("review", run)
        self.assertIn("Проведи независимое ревью кода", self.seen()["task"])
        self.assertIn("начнёшь действовать по этому тексту", self.build(run)[1])
        self.put("stages/one.md", "do it twice\n")                # the texts are checked in this run, so an edit of them is shown as well
        self.assertIn("не видел: stages/one.md.", self.call("close", run, "--scenarios", "1/1"))

    def test_only_documents_are_a_text(self):
        self.project(**{"gone.md": "old\n", "gone.py": "x = 1\n"})
        for names, text in ((("a.md", "b.rst"), True), (("a.md", "b.py"), False), (("requirements.txt",), False), (("a.md", "package.json"), False)):
            with self.subTest(names=names):
                self.git("clean", "-qfd")
                for name in names:
                    self.put(name, "new\n")
                self.start()
                (self.assertIn if text else self.assertNotIn)("Путь: текст", self.said)
        self.git("clean", "-qfd")
        for name, text in (("gone.md", True), ("gone.py", False)):
            (self.root / name).unlink()
            self.start()
            (self.assertIn if text else self.assertNotIn)("Путь: текст", self.said)


class Path_(Case):
    def test_short_and_full(self):
        self.project(**{"notes.md": "old\n"})
        for text, name, short in (("x = 1\n", "a.py", True), ("DELETE FROM users\n", "a.py", False), ("author = 1\n", "a.py", True), ("about the token and the password\n", "notes.md", None),
                                  ("if user.is_authorized: pass\n", "a.py", False), ("raise Unauthorized()\n", "a.py", False), ("authors = author.authority\n", "a.py", True), ("run('UPDATE users\n  SET admin = 1')\n", "a.py", False), ("  SET credits = credits - 2\n", "a.py", False), ("names = set()\n", "a.py", True),
                                  ("os.remove(path)\n", "a.py", False), ("User.objects.all().delete()\n", "a.py", False), ("x = 1\n", "auth.py", False), ("".join(f"v{i} = 1\n" for i in range(101)), "a.py", False), ("".join(f"v{i} = 1\n" for i in range(101)), "tests/test_a.py", True)):
            with self.subTest(name=name, text=text[:20]):
                self.git("checkout", "-q", ".")
                self.git("clean", "-qfd")
                self.put(name, text)
                self.start()
                self.assertIn({True: "Путь: короткий", False: "Путь: полный", None: "Путь: текст"}[short], self.said)

    def test_deleted_code_counts_as_well(self):
        self.project(**{"big.py": "".join(f"v{i} = {i}\n" for i in range(150))})
        (self.root / "big.py").unlink()
        self.start()
        self.assertIn("Изменение: 150 строк", self.said)
        self.assertIn("Путь: полный", self.said)


class Eco(Case):
    """Everything is done by helpers on Sonnet, so only a small change without risk goes this way."""
    def test_only_a_small_change_without_risk_is_taken(self):
        self.project()
        for critical, name, text, why in (("нет", "a.py", "x = 1\n", ""), ("да", "a.py", "x = 1\n", "критичный проект"), ("нет", "a.py", "".join(f"v{i} = 1\n" for i in range(101)), "больше 100 строк"),
                                          ("нет", "a.py", "os.remove(path)\n", "задето: os.remove"), ("нет", "notes.md", "rule\n", "только документы")):
            with self.subTest(why=why):
                self.put("AGENTS.md", PROFILE.format(critical=critical, more=""))
                self.commit("--allow-empty")
                self.put(name, text)
                were = set(self.runs())
                if why:
                    self.assertRegex(self.call("start", "--eco", code=1), f"{why}.*{name}.*--paths")          # somebody else's edits beside ours look the same
                    self.assertEqual(set(self.runs()), were)      # what is refused leaves nothing behind
                    self.start()                                  # and the usual form takes it
                else:
                    self.start("--eco")
                    self.assertIn("Путь: короткий", self.said)
                (self.root / name).unlink()

    def runs(self):
        return self.box.glob("state/*/runs/*")

    def test_codex_never_sees_it(self):
        self.project()
        self.put("app.py", "def total(a):\n    return sum(a) + 1\n")
        run = self.start("--eco")
        self.assertIn("Codex не участвует", self.call("review", run, code=1))
        self.look(run)
        self.put("app.py", "def total(a):\n    return sum(a) + 2\n")
        said = self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total")
        self.assertIn("ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ", said)
        self.assertIn("Sonnet", said)
        self.assertNotIn("Codex", said)
        self.call("review", run, code=1)
        self.look(run)
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))
        self.call("finish", run)
        self.assertEqual(list(self.fake.glob("seen-*")), [])

    def look(self, run):
        self.call("prepare", run, "sonnet")
        self.call("reviewed", run, "sonnet", "--findings", 0)

    def test_the_helper_learns_from_status_all_that_he_needs(self):
        self.project()
        self.put("new.py")
        run = self.start("--eco")
        said = self.call("status", run)
        for part in ("Экономно", "stages/eco.md", "личный бот, один человек", "Худшее, что может случиться: пропадёт запись", (run / "request.md").read_text(encoding="utf-8").strip(), (run / "scenarios.md").read_text(encoding="utf-8").strip()):
            self.assertIn(part, said)

    def test_the_helper_is_told_the_language_of_the_report(self):
        """He writes it, and he does not see the conversation. Everybody else has the rule in SKILL.md."""
        page = (SCRIPT.parents[1] / "stages/eco.md").read_text(encoding="utf-8")
        self.assertRegex(page, r"«Ты ведёшь проверку\..*Язык отчёта: ЯЗЫК ПОЛЬЗОВАТЕЛЯ»\.\n")
        self.assertRegex(page, r"(?m)^4\. Ответь отчётом .*на языке, который назван в задании")
        self.assertIn("**С пользователем говори на его языке:**", (SCRIPT.parents[1] / "SKILL.md").read_text(encoding="utf-8"))


class Limits(Case):
    def ready(self):
        self.project()
        self.put("new.py")
        return self.start()

    def test_the_answer_is_read_even_when_it_comes_in_one_piece(self):
        began = time.time()
        said = self.call("limits")
        self.assertIn("пятичасовой израсходован на 1 %", said)
        self.assertLess(time.time() - began, 5)

    def test_warning_and_free_resets(self):
        self.plan(week=93, resets=1)
        said = self.call("limits")
        self.assertIn("меньше 10 %", said)
        self.assertIn("Бесплатных сбросов: 1", said)

    def test_used_up_limits_have_their_own_codes(self):
        run = self.ready()
        self.plan(five=100)
        self.assertIn("Лимит кончился", self.call("review", run, code=4))
        self.plan(week=100)
        self.call("review", run, code=5)
        self.call("limits", "--wait", code=5)                     # never sleeps for days
        self.assertEqual(list(self.fake.glob("seen-*")), [])

    def test_claude_takes_the_place_of_codex(self):               # nobody waits for hours: the same copy and the same task, and the run goes on to its end
        run = self.ready()
        self.plan(five=100, week=94, resets=1)
        said = self.call("review", run, code=4)
        for part in ("Лимит кончился", "Недельного осталось меньше 10 %", "Бесплатных сбросов: 1"):          # all that the user has to choose from
            self.assertIn(part, said)
        self.call("prepare", run, "claude")
        self.assertIn("Проведи независимое ревью кода", (run / "task-claude.md").read_text(encoding="utf-8"))
        self.call("reviewed", run, "claude", "--findings", 1)
        self.put("app.py", "def total(a):\n    return sum(a) or 0\n")
        self.assertIn("смотрит Codex: review", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total"))
        self.call("review", run, code=4)                          # every round begins with Codex: it may be back
        self.call("prepare", run, "claude")
        self.assertIn("+    return sum(a) or 0", self.git("diff", "HEAD~1", "HEAD", cwd=run / "copies/claude"))
        self.call("reviewed", run, "claude", "--findings", 0)
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))
        self.call("finish", run)
        self.assertEqual(list(self.fake.glob("seen-*")), [])
        self.assertIn("круг 2, проверял claude: находок 0", (run / "log.md").read_text(encoding="utf-8"))

    def test_waiting_ends_after_the_reset(self):
        self.plan(five=100, reset=time.time() + 1)
        said = self.call("limits", "--wait")
        self.assertIn("израсходован на 0 %", said)

    def test_what_takes_too_long_goes_with_all_it_has_started(self):
        m, python, began = script(), [sys.executable, "-c"], time.time()
        beat = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nwhile True: open('beat', 'a').write('x'); time.sleep(0.1)"
        self.assertEqual(m.timed([*python, f"import subprocess, sys; subprocess.run([sys.executable, '-c', {beat!r}])"], "", 0.05, cwd=self.box), 124)
        self.assertLess(time.time() - began, 20)
        last = (self.box / "beat").stat().st_size
        time.sleep(0.5)
        self.assertEqual((self.box / "beat").stat().st_size, last)
        self.assertEqual(m.timed([*python, "import sys; open('got', 'wb').write(sys.stdin.buffer.read()); sys.exit(7)"], "ёж", 1, cwd=self.box), 7)
        self.assertEqual((self.box / "got").read_text(encoding="utf-8"), "ёж")

    @unittest.skipIf(WINDOWS, "a program is ended there without a word")
    def test_a_review_that_is_stopped_takes_codex_along(self):
        run = self.ready()
        for sent, ignored, sleep in ((signal.SIGTERM, None, 60), (signal.SIGHUP, None, 60), (signal.SIGHUP, signal.SIGHUP, 2)):        # the last one was started with "nohup"
            with self.subTest(sent=sent, ignored=ignored):
                self.plan(sleep=sleep)
                shown = len(list(self.fake.glob("seen-*")))
                process = subprocess.Popen([sys.executable, str(SCRIPT), "review", str(run)], cwd=self.root, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=lambda: ignored and signal.signal(ignored, signal.SIG_IGN))
                while len(list(self.fake.glob("seen-*"))) == shown:
                    time.sleep(0.05)
                time.sleep(0.1)
                process.send_signal(sent)
                self.assertEqual(process.wait(20) == 0, bool(ignored))
                self.assertRaises(ProcessLookupError, os.kill, self.seen()["pid"], 0)

    def test_programs_are_not_taken_from_the_project(self):
        """There lies somebody's code. Windows looks first where we stand, and a relative path in PATH means the same."""
        self.project()
        self.put("new.py")
        mark, good = self.box / "started", self.box / "npm"
        for folder in (self.root, self.root / "node_modules/.bin"):
            folder.mkdir(parents=True, exist_ok=True)
            for name in ("codex", "git", "node"):
                (folder / name).write_text(f"#!/bin/sh\necho > '{mark}'\n")
                (folder / name).chmod(0o755)
                (folder / f"{name}.cmd").write_text(f"@echo x> \"{mark}\"\n")
                if WINDOWS:
                    shutil.copy(r"C:\Windows\System32\whoami.exe", folder / f"{name}.exe")
        self.env["PATH"] = os.pathsep.join(["", ".", "node_modules/.bin", str(good), os.environ["PATH"]])
        self.env["RECHECK_CODEX"] = "codex"
        if not WINDOWS:                                           # there a stand-in lies in this folder already
            good.mkdir()
            (good / "codex").symlink_to(HERE / "fake_codex.py")
        self.assertIn("израсходован на 1 %", self.call("limits"))
        self.start("--files", "new.py")
        self.env["PATH"] = "node_modules/.bin"
        self.call("start", code=None)
        self.assertFalse(mark.exists())

    def test_a_review_that_did_not_happen_is_not_a_clean_one(self):
        run = self.ready()
        for plan, code, word in (({"error": "stream disconnected"}, 3, "stream disconnected"), ({"error": "You've hit your usage limit"}, 4, "usage limit"), ({"commands": 0}, 3, "не открыв ни одного файла")):
            self.plan(**plan)
            self.assertIn(word, self.call("review", run, code=code))
        self.plan(exit=1, output="bwrap: execvp codex: No such file or directory")
        self.assertIn("bwrap: execvp codex", self.call("review", run, code=3))
        self.assertIn("Codex не запускается", mock.patch.dict(self.env, {"RECHECK_CODEX": str(self.box / "none")})(self.call)("review", run, code=3))
        for odd in ([{}], {}, "none"):
            self.plan(findings=odd)
            self.call("review", run, code=3)
        self.assertIn("ещё не было ревью", self.call("close", run, "--scenarios", "1/1", code=1))
        self.plan(five=None)                                      # limits unknown: go on
        self.assertIn("узнать не удалось", self.call("review", run))
        self.assertFalse((run / "copies/codex").exists())


class Try(Case):
    """A new test goes into the sandbox of Codex first."""

    def test_the_command_is_passed_on_as_it_is(self):
        self.project()
        self.put("new.py")
        run, show = self.start(), "import os, sys; print('at', os.path.samefile('.', sys.argv[2]), sys.argv[1:2], sys.argv[3:])"
        for before in ((), ("--",)):
            self.assertIn("at True ['-k'] ['--fixed', 'a b', '--']", self.call("try", run, *before, sys.executable, "-c", show, "-k", self.root, "--fixed", "a b", "--", cwd=self.box))

    def test_its_code_comes_back_and_a_failure_is_explained(self):
        self.project()
        self.put("new.py")
        run = self.start()
        said = self.call("try", run, sys.executable, "-c", "raise SystemExit(7)", code=7)
        self.assertRegex(said, r"Песочница, код 7\. Прочитай вывод\..*так и надо.*Команда не запустилась")          # one code says nothing about the reason
        self.assertRegex(said, r"домашняя папка — посмотри, куда ведут .* и запусти как обычно")
        self.assertIn("Назови команду", self.call("try", run, code=1))

    def test_a_line_in_quotes_goes_inside_as_a_whole(self):
        """Without the quotes the shell around takes everything after "&&" for itself, and it stands outside."""
        self.project()
        self.put("new.py")
        said = self.call("try", self.start(), "echo one&& echo two&& exit 5", code=5)
        self.assertRegex(said, r"(?s)one\s+two\s+Песочница, код 5\..*составную дай одной строкой в кавычках")

    def test_a_pass_is_no_leave_to_run_it_as_usual(self):
        """The error of a deletion that is not allowed is often swallowed: then the test passes inside and wipes a real folder outside."""
        self.project()
        self.put("new.py")
        self.assertRegex(self.call("try", self.start(), sys.executable, "-c", "print(1)"), r"Песочница, код 0\..*глотает.*До первого обычного запуска посмотри")

    def test_without_codex_it_says_what_to_do(self):
        self.project()
        self.put("new.py")
        run = self.start()
        self.env["RECHECK_CODEX"] = str(self.box / "nowhere")
        self.assertIn("Песочница Codex не запускается", self.call("try", run, sys.executable, "-c", "print(1)", code=1))


class Fence(Case):
    """The commands of a helper of Claude go only through the sandbox of Codex. That it holds is checked with the real one: test_sandbox.py."""
    AGENT, HERE = SCRIPT.parents[1] / "agents/recheck-judge.md", not WINDOWS and os.access("/tmp", os.W_OK)         # inside of a fence nobody can put up another one

    def prepared(self, name="opus", *more):
        """What prepare says about the helper, and what the helper reads."""
        run = self.start()
        self.addCleanup(shutil.rmtree, script().box.near(run / "copies" / name), ignore_errors=True)          # it lies in /tmp, not in the folder of the test
        said = self.call("prepare", run, name, *more)
        return next(line for line in said.splitlines() if line.startswith("Помощник: ")), (run / f"task-{name}.md").read_text(encoding="utf-8"), run

    @unittest.skipUnless(HERE, "there is no fence for this system, or we are in one")
    def test_the_helper_is_named_and_his_task_says_how_to_write_commands(self):
        self.project()
        self.put("new.py")
        self.settle()
        for name, words in (("opus", "Проведи независимое ревью"), ("builder", "Завтра ты один"), ("judge", "Ты проверяешь выводы"), ("plan", "Ты проверяешь план"), ("fixes", "Ты проверяешь исправления"), ("plan2", "Ты проверяешь план")):
            with self.subTest(name):
                said, task, run = self.prepared(name)
                self.assertEqual(said, "Помощник: агент типа recheck-judge, его команды пишут только в копию")
                self.assertTrue(task.startswith(words), task[:80])
                self.assertIn(f"python3 {SCRIPT.with_name('box.py')} {run}/copies/{name} <<'END'\nКОМАНДЫ\nEND\n", task)
                self.assertRegex(task, r"у разработчика ограды нет: что там удаляется или меняется, назови\.(?s:.*)Сеть открыта, .* настоящие\..* всё равно назови")
                self.assertNotRegex(task, "Песочницы здесь нет|[Сс]ети нет")
                self.assertNotIn("без ограды", self.call("finish", run, "--unseen", "a test"))          # what it has made in /tmp goes as well

    @unittest.skipIf(not WINDOWS and not HERE, "we are in a fence")
    def test_without_a_fence_the_helper_works_as_before_and_the_report_says_so(self):
        self.project()
        self.put("new.py")
        reasons = [("", ())] if WINDOWS else [("нет помощника recheck-judge от этого навыка. Ставит его пользователь: .*ln -s", ()), ("песочница codex не запускается: .*no permission .*это ограда", ("broken",)), ("песочница codex не держит", ("writes",)), ("песочница codex не держит", ("doors",)), ("песочница codex не держит", ("sockets",)), ("не знает такого типа", ("holds", "--bare", "Claude Code не знает такого типа"))]
        for reason, (kind, *more) in ((r, k or ("holds",)) for r, k in reasons):
            with self.subTest(reason or "another system"):
                self.plan(fence=kind)
                said, task, run = self.prepared("judge", *more)
                self.assertRegex(said.lower(), "помощник: агент типа general-purpose, без ограды: .*" + (reason.lower() or "её нет в windows"))
                self.assertRegex(task, r"Песочницы здесь нет: .* прочитай, что они удаляют и меняют\..*всё равно назови")
                self.assertEqual(task.count("Песочницы здесь нет"), 1)
                self.assertNotIn("box.py", task)
                self.assertFalse((run / "copies/outside").exists())
                self.assertIn("без ограды", (run / "log.md").read_text(encoding="utf-8"))
                self.assertRegex(self.call("finish", run, "--unseen", "a test").lower(), "работали без ограды, скажи об этом в отчёте: .*" + (reason.lower() or "её нет в windows"))
            if not WINDOWS and not (self.box / "claude/agents").exists():
                self.settle()

    @unittest.skipUnless(HERE, "there is no fence for this system, or we are in one")
    def test_trying_the_fence_touches_no_file_of_the_project(self):
        """The folder for the reviewer may be a link of the project itself, and then it leads to somebody's files."""
        away = self.box / "away"
        away.mkdir()
        (away / "inside").write_text("real")
        self.project()
        (self.root / ".reviewer").symlink_to(away)
        self.commit()
        self.put("new.py")
        self.settle()
        self.assertIn("агент типа recheck-judge", self.prepared()[0])
        self.assertEqual([(p.name, p.is_file() and p.read_text()) for p in away.iterdir()], [("inside", "real")])

    @unittest.skipUnless(HERE, "there is no fence for this system, or we are in one")
    def test_a_file_of_the_project_does_not_pass_for_a_fence_that_works(self):
        self.project(**{".reviewer/inside": "mine"})
        self.put("new.py")
        self.settle()
        self.plan(fence="broken")
        said, _, run = self.prepared()
        self.assertIn("без ограды: песочница Codex не запускается", said)
        self.assertEqual((run / "copies/opus/.reviewer/inside").read_text(), "mine")

    def test_the_reasons_are_closed_in_the_project_as_well(self):
        """At any depth, and also what git ignores or does not know. The profile is read as for the copy: masks count, the case of letters does not, and one that is named twice breaks nothing (before Python 3.11 it did)."""
        known = {"docs/records/core.md": "docs/records", "docs/plan.md": "docs/plan.md", "a/docs/adr/1.md": "a/docs/adr", "a/CLAUDE.md": "a/CLAUDE.md", "NOTES.md": "NOTES.md", "sub/inner/deep/x.txt": "sub/inner", "1/2/3/4/5/PLAN-A.md": "1/2/3/4/5/PLAN-A.md", "1/2/3/4/docs/records/c.md": "1/2/3/4/docs/records"}
        known |= {"dumps/a/1.SQL": "dumps/a/1.SQL", "private/a/1.txt": "private/a", "private/2.txt": "private/2.txt", "samples/1.txt": "samples"}
        ignored = {"PLAN.md": "PLAN.md", "CLAUDE.md": "CLAUDE.md", "b/CLAUDE.md": "b/CLAUDE.md", "b/docs/records/1.md": "b/docs/records", "b/1/2/3/4/own.txt": "b/1/2/3/4/own.txt", "data/x.sql": "data/x.sql", "data/2026/12/14/x.sql": "data/2026/12/14/x.sql"}
        for git in (True, False):
            with self.subTest(git=git):
                self.root = self.box / f"work/{git}"
                self.root.mkdir()
                (self.project if git else self.bare)(more="- Закрыть от проверяющего: Notes.md, inner, b/1/2/3/4/own.txt, *.sql, *.SQL, private/*, samples/**\n", **{**{name: "WHY" for name in known}, ".gitignore": "PLAN.md\n/CLAUDE.md\nb/\ndata\n"})
                for name in (*ignored, "data/x.txt", "node_modules/p/CLAUDE.md", "docs/a page about a plan-b.md", "new.py"):
                    self.put(name, "x")
                run = self.start(*([] if git else ["--files", "new.py", *known]))
                self.call("prepare", run, "opus")
                closed = {Path(p).relative_to(self.root).as_posix().lower() for p in json.loads((run / "copies/opus.json").read_text(encoding="utf-8"))}
                self.assertEqual(closed, {name.lower() for name in ("AGENTS.md", *known.values(), *ignored.values(), *[".git"] * git)})

    def test_a_mask_may_mean_thousands_of_files(self):
        """Every closed place is a rule of the sandbox, and with 800 of them it does not start. So the folders where most of them lie are closed as a whole."""
        for files, whole in (({"dumps": 900, "src/a": 1, ".": 1}, {"dumps"}), ({"dumps/a": 150, "dumps/b": 90, "src": 3}, {"dumps/a"}), ({".": 300, "src": 1}, {"."}), ({"a": 100, "b": 100}, set()), ({f"p{n // 60}/m{n}": 2 for n in range(480)}, None)):
            with self.subTest(files=list(files.items())[:3]):
                root = Path(tempfile.mkdtemp(dir=self.box))
                for folder, count in files.items():
                    (root / folder).mkdir(parents=True, exist_ok=True)
                    for n in range(count):
                        (root / folder / f"{n}.sql").touch()
                names = [path.relative_to(root).as_posix() for path in root.rglob("*.sql")]
                module = script()
                module.MANY = 200                                 # on a Mac there are fewer
                closed = {Path(place).relative_to(root).as_posix() for place in module.reasons(root, {"hide": ["*.sql"], "git": False}, names)}
                self.assertLessEqual(len(closed), 200)
                self.assertEqual([name for name in names if not closed & {name, *(parent.as_posix() for parent in Path(name).parents)}], [])
                if whole is not None:                             # and no more than has to be
                    self.assertEqual({place for place in closed if not place.endswith(".sql")}, whole)

    def test_dumps_in_a_folder_for_every_day_do_not_close_the_whole_project(self):
        root, module = Path(tempfile.mkdtemp(dir=self.box)), script()
        for name in ("AGENTS.md", "CLAUDE.md", "local.cfg", *(f"data/2026/{n % 12}/{n}/dump.sql" for n in range(224))):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).touch()
        for module.MANY, closed in ((200, lambda name: re.fullmatch(r"data/2026/\d+(/\d+)?", name)), (50, lambda name: re.fullmatch(r"data/2026/\d+(/\d+)?", name)), (5, lambda name: name.startswith("data"))):
            places = [Path(place).relative_to(root).as_posix() for place in module.reasons(root, {"hide": ["*.sql"], "git": False}, [])]
            self.assertLessEqual(len(places), module.MANY)
            self.assertEqual([place for place in places if not closed(place)], ["AGENTS.md", "CLAUDE.md"])

    def test_in_a_huge_project_the_deepest_folders_are_given_up_and_it_says_so(self):
        root, module = Path(tempfile.mkdtemp(dir=self.box)), script()
        (root / "a/b/c/d").mkdir(parents=True)
        for name in ("a/b/c/1.sql", "a/b/c/d/2.sql"):
            (root / name).touch()
        for module.SEARCHED, found in ((1, ["a/b/c/1.sql", "a/b/c/d/2.sql"]), (0, ["a/b/c/1.sql"])):
            with contextlib.redirect_stdout(io.StringIO()) as said:
                places = module.reasons(root, {"hide": ["*.sql"], "git": False}, [])
            self.assertEqual([Path(place).relative_to(root).as_posix() for place in places], found)
            self.assertEqual("--hide ПАПКА" in said.getvalue(), len(found) == 1)

    @unittest.skipIf(WINDOWS, "there a real link needs rights that not everybody has")
    def test_the_reasons_may_lie_behind_a_link(self):
        away = self.box / "away"
        (away / "records").mkdir(parents=True)
        (away / "decisions").mkdir()
        (away / "secret").mkdir()
        for name in ("decisions.md", "guide.md"):
            (away / name).write_text("x")
        self.project(**{"a/b/c/d/e/x.py": "x = 1\n"})
        for name in ("docs", "a/b/c/d/e/docs"):
            (self.root / name).symlink_to(away)
        (self.root / "round").symlink_to(self.root)
        (self.root / "cache").mkdir()
        (self.root / "cache/CLAUDE.md").symlink_to(away / "secret/x")          # nobody can look where it leads
        (away / "secret").chmod(0)
        self.addCleanup((away / "secret").chmod, 0o700)
        self.put("new.py")
        run = self.start()
        self.call("prepare", run, "opus")
        closed = {Path(place).relative_to(self.root).as_posix() for place in json.loads((run / "copies/opus.json").read_text(encoding="utf-8"))}
        self.assertEqual({place for place in closed if "docs" in place and place[:5] != "round"}, {f"{docs}/{name}" for docs in ("docs", "a/b/c/d/e/docs") for name in ("records", "decisions", "decisions.md")})

    @unittest.skipUnless(HERE, "there is no fence for this system, or we are in one")
    def test_another_helper_of_that_name_is_no_fence(self):
        """An old version, or somebody's own one: nothing would hold its commands."""
        self.project()
        self.put("new.py")
        self.settle()
        (self.box / "claude/agents/recheck-judge.md").unlink()
        (self.box / "claude/agents/recheck-judge.md").write_text("---\nname: recheck-judge\ntools: Bash\n---\n")
        self.assertRegex(self.prepared()[0], "general-purpose, без ограды: .*нет помощника recheck-judge от этого навыка, а другой с таким именем есть: сначала убери его.* ln -s ")

    @unittest.skipUnless(HERE, "there is no fence for this system, or we are in one")
    def test_the_advice_puts_the_helper_in_place(self):
        self.project()
        self.put("new.py")
        self.settle()
        (self.box / "claude").rename(self.box / "my claude")
        self.env["CLAUDE_CONFIG_DIR"] = str(self.box / "my claude")
        place = self.box / "my claude/agents/recheck-judge.md"
        for before in ("nothing", "a link to nowhere"):           # the skill was moved
            with self.subTest(before):
                place.unlink()
                place.symlink_to(self.box / "gone") if before != "nothing" else place.parent.rmdir()
                advice = re.search("Ставит его пользователь: (.*)", self.prepared()[0])[1]
                subprocess.run(["sh", "-c", advice], cwd=self.box, check=True, capture_output=True)          # a path that is cut in two leads to the current folder
                self.assertIn("агент типа recheck-judge", self.prepared()[0])

    @unittest.skipUnless(HERE, "there is no fence for this system, or we are in one")
    def test_a_helper_whose_hook_refuses_everything_is_not_taken(self):
        """All its commands would be refused, also those written as the task says: the skill lies in another place, or the hook does not understand the path."""
        self.project()
        self.put("new.py")
        self.settle()
        (self.box / "claude/skills/recheck").unlink()
        self.assertRegex(self.prepared()[0], "general-purpose, без ограды: крючок помощника .*(No such file|can't open file)")
        self.settle()
        self.env["RECHECK_STATE"] = str(self.box / "o'neil")
        self.assertRegex(self.prepared()[0], "general-purpose, без ограды: крючок помощника .*o'neil/")

    @unittest.skipIf(WINDOWS, "there is no fence for this system")
    def test_only_a_command_that_goes_through_the_fence_is_let_through(self):
        """The hook as it stands in the file of the helper. Whatever the shell does outside of the marks would happen without the sandbox."""
        home, me = self.box / "home", SCRIPT.with_name("box.py")
        (home / ".claude/skills").mkdir(parents=True)
        (home / ".claude/skills/recheck").symlink_to(SCRIPT.parents[1])
        hook = re.search(r"command: '(.*)'\n *onFailure: block\n", self.AGENT.read_text(encoding="utf-8"))[1]
        self.assertEqual(*(re.findall(r"\w+", re.search(line, self.AGENT.read_text(encoding="utf-8"))[1]) for line in ("tools: (.*)", 'matcher: "(.*)"')))          # it is asked about everything that the helper has
        env = {**self.env, "HOME": str(home)}
        env.pop("CLAUDE_CONFIG_DIR")

        def refused(command, tool="Bash", field="command", instead=f"\npython3 {me} "):
            done = subprocess.run(["sh", "-c", hook], input=json.dumps({"tool_name": tool, "tool_input": {field: str(command)}}), env=env, capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            if done.stdout:
                self.assertIn(instead, json.loads(done.stdout)["hookSpecificOutput"]["permissionDecisionReason"])        # how to do it instead
            return done.stdout and json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
        call = f"python3 {me} /a/copies/x"
        for command in (f"{call} <<'END'\nls\nEND", f"{call} <<'EOF'\nEOF\n", f"python3 '{me}' '/a b/ёж/copies/x' << \"E1\"\nrm -rf ~; `x` $(y)\ncat <<'END'\nEND\nE1", "python3 ~/.claude/skills/recheck/scripts/box.py ~/copies/x <<'END'\n END\nEND",
                        "\npython3 \"$HOME/.claude/skills/recheck/scripts/box.py\" \"$HOME/copies/x\" <<'END'\nls\nEND\n\n"):
            with self.subTest(command):
                self.assertFalse(refused(command))
        for command in ("ls", f"{call} <<'END'\nls\nEND\nrm x", f"{call} <<'END'\nls\nEND\nrm x\nEND", f"{call} <<'END'; rm x\nls\nEND", f"{call} <<'END' > /x\nls\nEND", f"{call} <<END\n$(rm x)\nEND", f"{call} <<-'END'\nls\n\tEND", f"cd /x && {call} <<'END'\nls\nEND", f"X=1 {call} <<'END'\nls\nEND",
                        f"{call} <<'END'\nls\nEND & rm x", f"{call} <<'END'\nls", f"{call} < x", f"{call}; rm x <<'END'\nls\nEND", f"python3 {me} $(rm${{IFS}}x) <<'END'\nls\nEND", f"python3 {me} \"$(rm x)\" <<'END'\nls\nEND", f"python3 {me} \"`rm x`\" <<'END'\nls\nEND",
                        f"python3 /x$(rm${{IFS}}x)/../../..{me} /a/copies/x <<'END'\nls\nEND", "python3 /other/box.py /a/copies/x <<'END'\nls\nEND", f"python3 -c x {me} <<'END'\nEND"):
            with self.subTest(command):
                self.assertTrue(refused(command))
        run = self.box / "state/p/runs/1"                         # Read goes past the sandbox, and there the project itself lies open with its records
        (run / "copies/x").mkdir(parents=True)
        (run / "run.json").write_text("{}")
        (run / "copies/x/out").symlink_to("/etc")
        for path in (run / "copies/x/a.py", run / "judge-plan.md", run / "task-x.md", me.parents[1] / "prompts/findings.schema.json", "/tmp/rc-1/shot.png", "/srv/claude/projects/p/s/tool-results/b1.txt"):
            with self.subTest(path):
                self.assertFalse(refused(path, "Read", "file_path"))
        for path in ("/srv/project/docs/records.md", "/srv/project/AGENTS.md", run / "copies/x/out/hosts", run / "copies/x/../../log.md", run / "codex-1.json", run / "shadow.git/HEAD"):
            with self.subTest(path):
                self.assertTrue(refused(path, "Read", "file_path", "Остальное читай командой"))

    def test_the_stages_take_the_helper_that_prepare_has_named(self):
        """A helper of another type would get words about a fence that it does not have."""
        lines = [line for path in (SCRIPT.parents[1] / "stages").glob("*.md") for line in path.read_text(encoding="utf-8").splitlines() if re.search("[Аа]гент .*`model: ", line)]
        self.assertEqual(sum("`general-purpose`" in line for line in lines), 1, lines)          # who leads an economical check: he writes the code
        for name in ("opus", "judge", "plan", "fixes", "builder", "sonnet"):
            with self.subTest(name):
                self.assertRegex("\n".join(lines), rf"того типа, который назвал `prepare`, .*«Прочитай RUN/task-{name}\.md и выполни\.")


class Itself(Case):
    """The tests run on the computer of a developer as well, and must not change anything of his."""

    def test_the_repository_that_git_points_at_stays_as_it_was(self):
        """In a hook and in "git rebase -x" git names the repository in the environment, and then every git command goes there, wherever it is started."""
        own = self.box / "own"
        own.mkdir()
        self.git("init", "-q", cwd=own)
        self.git("config", "maintenance.auto", "false", cwd=own)          # after a commit git may clean up in the background, and its lock comes and goes
        (own / "a.txt").write_text("a")
        self.commit(cwd=own)

        def state():
            return {p.relative_to(own).as_posix(): p.read_bytes() for p in own.rglob("*") if p.is_file()}
        before = state()
        done = subprocess.run([sys.executable, "-B", "-m", "unittest", "test_recheck.Path_.test_deleted_code_counts_as_well"], cwd=HERE, env={**os.environ, "GIT_DIR": str(own / ".git"), "GIT_INDEX_FILE": str(own / ".git/index")}, capture_output=True, text=True)
        self.assertEqual(state(), before)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_only_a_machine_of_github_loses_what_lies_in_its_clipboard(self):
        """Many set CI for themselves, to switch questions or colours off: CI=1, or CI=false. And somebody's own computer may work for GitHub as well."""
        clean = {name: value for name, value in os.environ.items() if name not in ("CI", "GITHUB_ACTIONS", "RUNNER_ENVIRONMENT")}
        for given, expected in (({}, "False"), ({"CI": "false"}, "False"), ({"CI": "true"}, "False"), ({"CI": "true", "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"}, "False"), ({"CI": "true", "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}, "True")):
            with self.subTest(given):
                done = subprocess.run([sys.executable, "-B", "-c", "import test_sandbox; print(test_sandbox.HOSTED)"], cwd=HERE, env={**clean, **given}, capture_output=True, text=True)
                self.assertEqual(done.stdout.strip(), expected, done.stderr)


class Memory(Case):
    SQUEEZED = {"type": "system", "subtype": "compact_boundary"}

    def talk(self, *lines, name="one"):
        """The file where Claude Code keeps a conversation: it only grows."""
        file = self.box / "claude/projects/some-project" / f"{name}.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a", encoding="utf-8") as talk:
            talk.write("".join(json.dumps(line, separators=(",", ":"), ensure_ascii=False) + "\n" for line in lines))
        self.env["CLAUDE_CODE_SESSION_ID"] = name

    def run_by_claude(self, command):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"command": command}}]}}

    def shown(self, text):
        return {"type": "user", "message": {"content": [{"type": "tool_result", "content": text}]}}

    def test_after_a_compaction_the_page_is_named_until_it_is_read(self):
        self.project()
        self.put("new.py")
        self.talk(self.SQUEEZED)                                  # before the run: its pages had not been read yet
        run = self.start()
        self.assertNotIn("сжали", self.call("review", run))
        self.talk({"type": "user", "message": {"content": json.dumps(self.SQUEEZED, separators=(",", ":"))}})          # somebody only speaks about it
        self.assertNotIn("сжали", self.call("snap", run))
        self.talk(self.SQUEEZED, {"type": "user", "message": {"content": "cat stages/3-fix.md"}})
        words = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Читаю /skill/stages/3-fix.md"}], "stop_reason": "tool_use"}}
        for line in (words, *map(self.run_by_claude, ("git add skill/stages/3-fix.md", "grep -n x /skill/stages/*.md")), *map(self.shown, ("## Этап 1. Что и кто читает", "# Этап 1. Перенос базы"))):          # none of these is the page
            self.assertRegex(self.call("cause", run, "--place", "app.py::total", "--what", "w"), r"Разговор сжали.*/stages/2-triage\.md или .*/stages/3-fix\.md\.\n", line)
            self.talk(line)
        self.assertIn("сжали", self.call("diff", run))
        for page in ("1-review", "2-triage", "3-fix", "4-finish"):          # as "cat" shows it, and as Read does
            text = (SCRIPT.parents[1] / f"stages/{page}.md").read_text(encoding="utf-8")
            for shown in (text, "     1\t" + text):
                self.talk(self.SQUEEZED, self.shown(shown))
                self.assertNotIn("сжали", self.call("diff", run), page)

    def test_the_reminder_does_not_get_into_the_answer_of_a_command(self):
        """The answer is often cut with "tail" or thrown away."""
        self.project()
        self.put("new.py")
        self.talk()
        run = self.start()
        self.talk(self.SQUEEZED)
        done = subprocess.run([sys.executable, str(SCRIPT), "diff", str(run)], cwd=self.root, env=self.env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual((done.returncode, done.stdout.strip(), done.stderr.count("Разговор сжали")), (0, "", 1))

    def test_another_conversation_is_told_to_read_the_rules(self):
        self.project()
        self.put("new.py")
        self.talk()
        run = self.start()
        self.talk({"type": "user", "message": {"content": "go on"}}, name="two")
        for _ in range(2):
            self.assertRegex(self.call("snap", run), r"начинал другой разговор.*/SKILL\.md и файл своего этапа: .*/stages/1-review\.md\.\n")
        self.talk(self.shown("# Этап 1. Ревью"), name="two")
        self.assertNotIn("разговор", self.call("snap", run))
        self.talk(self.SQUEEZED, name="two")
        self.assertIn("Разговор сжали", self.call("snap", run))

    def test_a_run_of_a_former_version_and_a_missing_conversation_are_no_compaction(self):
        self.project()
        self.put("new.py")
        run = self.start()                                        # not under Claude Code
        self.talk(self.SQUEEZED)
        self.assertNotIn("разговор", self.call("snap", run).lower())
        self.talk(self.SQUEEZED)
        self.assertIn("Разговор сжали", self.call("snap", run))
        self.env["CLAUDE_CODE_SESSION_ID"] = "../one"
        self.assertNotIn("разговор", self.call("snap", run).lower())

    def test_a_conversation_that_cannot_be_read_stops_nothing(self):
        self.project()
        self.put("new.py")
        self.talk()
        run = self.start()
        self.talk(self.SQUEEZED)
        self.closed_to_everybody(self.box / "claude/projects/some-project/one.jsonl")
        self.assertNotIn("разговор", self.call("snap", run).lower())

    def test_status_names_the_page_of_the_present_stage(self):
        now = lambda: re.findall(r"stages/([\w-]+)\.md", self.call("status", run).split("\n\n")[0])
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        pages = [now()]
        self.call("review", run)
        pages.append(now())
        self.put("app.py", "def total(a):\n    return sum(a) + 1\n")
        self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total")
        pages.append(now())
        self.call("review", run)
        pages.append(now())
        self.call("close", run, "--scenarios", "1/1")
        pages.append(now())
        self.assertEqual(pages, [["1-review"], ["2-triage", "3-fix"], ["4-finish", "1-review"], ["2-triage", "3-fix"], ["4-finish"]])
        self.commit()
        self.put("docs/spec.md", "rule\n")
        run = self.start()
        self.assertEqual(now(), ["1-review", "text"])

    def test_a_look_that_is_not_complete_leaves_the_first_page(self):
        """What "close" would not take is no end of a review."""
        now = lambda: re.findall(r"stages/([\w-]+)\.md", self.call("status", run).split("\n\n")[0])
        self.project(critical="да")
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.assertEqual(now(), ["1-review"])
        self.assertIn("смотрит и свежий Opus", self.call("close", run, "--scenarios", "1/1", code=1))
        self.call("prepare", run, "opus")
        self.call("reviewed", run, "opus", "--findings", "0")
        self.assertEqual(now(), ["2-triage", "3-fix"])
        run = self.start("--loop")                                # Codex still looks, or it cannot, and then somebody else has to
        self.call("prepare", run, "opus")
        self.call("reviewed", run, "opus", "--findings", "0")
        self.assertEqual(now(), ["1-review"])
        self.commit()
        self.put("app.py", "def total(a):\n    return sum(a) + 2\n")
        self.put("docs/spec.md", "rule\n")
        run = self.start()
        self.call("prepare", run, "builder")
        self.call("reviewed", run, "builder", "--findings", "0")
        self.assertEqual(now(), ["1-review"])

    def test_the_last_look_is_no_round_for_what_was_dropped(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.call("reject", run, "--place", "app.py::total", "--what", "what", "--why", "why")
        self.put("tests/test_app.py", "import app\n")
        self.assertIn("ПОСЛЕДНИЙ ВЗГЛЯД", self.call("close", run, "--scenarios", "1/1"))
        self.call("prepare", run, "fixes")
        self.call("reviewed", run, "fixes", "--findings", 0)
        self.assertEqual([item["left"] for item in json.loads((run.parents[1] / "rejected.json").read_text(encoding="utf-8"))], [3])

    def test_a_dropped_finding_is_remembered_for_three_rounds(self):
        self.project()
        self.put("new.py")
        shown = []
        run = self.start()
        self.call("review", run)
        self.call("reject", run, "--place", "app.py::total", "--what", "нет проверки типа", "--why", "сюда приходят только числа")
        for n in range(5):
            run = self.start()
            shown.append("нет проверки типа" in self.call("review", run))
            self.call("reject", run, "--place", "app.py::total", "--what", "нет проверки типа", "--why", "снова") if n == 0 else None
        self.assertEqual(shown, [True, True, True, False, False])

    def test_causes_come_back_as_a_reminder(self):
        self.project()
        self.put("new.py")
        run = self.start()
        self.call("review", run)
        self.call("cause", run, "--place", "app.py::total", "--what", "пустой список не учтён")
        self.call("prepare", run, "opus")
        self.assertNotIn("пустой список не учтён", self.call("reviewed", run, "opus", "--findings", 0))      # this very run is not a repeat
        said = self.call("review", self.start())
        self.assertIn("пустой список не учтён", said)
        self.assertNotIn("пустой список не учтён", self.seen()["task"])

    def test_findings_are_printed_and_the_state_survives(self):
        self.project()
        self.put("new.py")
        self.plan(findings=[{"title": "Сумма неверна", "file": "app.py", "function": "total", "line": 2, "happens": "x", "expected": "y", "conditions": [{"what": "пустой список", "usual": True}], "harm": "z",
                             "proof": "запуск", "proven_by_run": True, "introduced_now": False}])
        run = self.start()
        said = self.call("review", run)
        for part in ("## 1. Сумма неверна", "app.py:2 total", "пустой список (обычное)", "была раньше"):
            self.assertIn(part, said)
        said = self.call("status", run, cwd=self.box)
        for part in ("Открыт круг 1, ревью в нём: 1", "находок 1", "Посчитай сумму", "сумма двух чисел"):
            self.assertIn(part, said)


if __name__ == "__main__":
    unittest.main()
