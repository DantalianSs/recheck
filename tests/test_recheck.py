"""Checks of the helper script with a stand-in for Codex: python3 -m unittest discover tests

No network, no real Codex, nothing outside temporary folders.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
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


class Case(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory(prefix="recheck-test-")
        self.addCleanup(box.cleanup)
        self.box = Path(box.name).resolve()
        self.root, self.fake = self.box / "work/project", self.box / "fake"
        self.root.mkdir(parents=True)
        self.fake.mkdir()
        self.plan()
        self.env = {**os.environ, "RECHECK_STATE": str(self.box / "state"), "RECHECK_CODEX": str(HERE / "fake_codex.py"), "FAKE_DIR": str(self.fake), "PYTHONDONTWRITEBYTECODE": "1",
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def plan(self, **what):
        (self.fake / "plan.json").write_text(json.dumps({"five": 1, "week": 7, **what}))

    def put(self, name, text="x = 1\n"):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text)

    def git(self, *arguments, cwd=None):
        return subprocess.run(["git", *arguments], cwd=cwd or self.root, env=self.env, check=True, capture_output=True, text=True).stdout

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
        done = subprocess.run([sys.executable, str(SCRIPT), *map(str, arguments)], cwd=cwd or self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode, code, f"{arguments[0]}: {done.stdout}\n{done.stderr}")
        return done.stdout + done.stderr

    def start(self, *arguments, cwd=None):
        self.said = self.call("start", *arguments, cwd=cwd)
        run = Path(self.said.split("Запуск: ")[1].splitlines()[0])
        (run / "request.md").write_text("Посчитай сумму")
        (run / "scenarios.md").write_text("1. сумма двух чисел")
        return run

    def seen(self):
        """What the last reviewer was shown."""
        return json.loads(sorted(self.fake.glob("seen-*"), key=lambda p: int(p.stem.split("-")[1]))[-1].read_text())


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
        self.env["HOME"] = str(self.root)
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

    def test_the_task_says_what_and_for_whom_but_not_why(self):
        self.project()
        self.put("new.py")
        self.call("review", self.start())
        task = self.seen()["task"]
        self.assertIn("Посчитай сумму", task)
        self.assertIn("личный бот, один человек", task)
        for word in ("{request}", "{where}", "{scope}", "пропадёт запись", "Критичный", "сценари", "сумма двух чисел"):
            self.assertNotIn(word, task)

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
        (self.root / "node_modules").symlink_to(store)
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

    def test_programs_open_only_themselves(self):
        home = self.box / "home"
        for name in (".local/bin/uv", ".local/share/pnpm/pnpm", ".nvm/versions/node/v1/bin/node", "bin/php"):
            (home / name).parent.mkdir(parents=True, exist_ok=True)
            (home / name).write_text("#!/bin/sh\n")
            (home / name).chmod(0o755)
        path = ":".join(str((home / n).parent) for n in (".local/bin/uv", ".local/share/pnpm/pnpm", ".nvm/versions/node/v1/bin/node", "bin/php"))
        code = f"import importlib.util as u,json,pathlib; s=u.spec_from_file_location('r',{str(SCRIPT)!r}); m=u.module_from_spec(s); s.loader.exec_module(m); print(json.dumps(m.tools(pathlib.Path('/nowhere'))))"
        done = subprocess.run([sys.executable, "-c", code], env={**self.env, "HOME": str(home), "PATH": path}, capture_output=True, text=True)
        self.assertEqual([p[len(str(home)):] for p in json.loads(done.stdout)], ["/.local/bin/uv", "/.local/share/pnpm/pnpm", "/.nvm/versions/node/v1", "/bin/php"])

    def test_codex_is_started_closed(self):
        self.project()
        self.put("new.py")
        self.call("review", self.start())
        line = " ".join(self.seen()["arguments"])
        for part in ("-m gpt-6.3-astra", 'model_reasoning_effort="high"', "--ephemeral", "--ignore-user-config", 'approval_policy="never"', 'web_search="disabled"', 'default_permissions="recheck"',
                     '":minimal"="read"', '":workspace_roots"={"."="write"}', 'shell_environment_policy.inherit="core"'):
            self.assertIn(part, line)
        self.assertNotIn("danger", line)
        self.assertNotIn(".ssh", line)


class Safe(Case):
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

    def test_a_failed_snapshot_is_not_silent(self):
        self.project()
        self.put("new.py")
        run = self.start()
        (run / "shadow.git/index.lock").write_text("")
        self.assertIn("Снимок кода не получился", self.call("snap", run, code=1))

    def test_finish_leaves_only_the_log(self):
        self.project()
        self.put("new.py")
        run = self.start()
        self.call("prepare", run, "judge")
        self.call("finish", run)
        self.assertFalse((run / "copies").exists() or (run / "shadow.git").exists() or (run / "tmp").exists())
        self.assertTrue((run / "log.md").exists())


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

    def test_once_looks_at_the_fixes_one_time(self):
        self.project()
        self.put("new.py")
        run = self.start()
        self.assertIn("Путь: короткий", self.said)
        self.call("review", run)
        self.fix(1)
        self.assertIn("ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total"))
        self.call("review", run)
        self.fix(2)
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1", "--fixed", "app.py::total"))

    def test_failing_scenarios_send_back_twice_and_then_stop(self):
        self.project()
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        for n in (1, 2):
            self.fix(n)
            self.assertIn("ЧИНИТЬ", self.call("close", run, "--scenarios", "1/2", "--fixed", "app.py::total"))
        self.assertIn("СТОП", self.call("close", run, "--scenarios", "1/2", "--fixed", "app.py::total"))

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
        self.call("prepare", run, "opus")
        self.call("reviewed", run, "opus", "--findings", 0)
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))

    def test_rules_of_the_decision(self):
        spec = importlib.util.spec_from_file_location("recheck", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
        loop = lambda *rounds, size=50, attempts=0, mode="loop": {"mode": mode, "size": size, "short": True, "attempts": attempts, "rounds": [{"fixed": list(r)} for r in rounds]}
        for data, fixed, passed, grown, verdict in (
                (loop(), [], 5, 0, "ГОТОВО"), (loop(), ["a"], 5, 10, "ЕЩЁ КРУГ"), (loop(), [], 4, 0, "ЧИНИТЬ"), (loop(attempts=2), ["a"], 4, 0, "СТОП"),
                (loop(["a"]), ["a", "a"], 5, 10, "СТОП"), (loop(["a"]), ["a", "b"], 5, 10, "ЕЩЁ КРУГ"), (loop(["a"], ["b"]), ["c"], 5, 10, "СТОП"), (loop(["a"], ["b"]), [], 5, 10, "ГОТОВО"),
                (loop(), ["a"], 5, 101, "СТОП"), (loop(size=300), ["a"], 5, 299, "ЕЩЁ КРУГ"), (loop(size=5), ["a"], 5, 100, "ЕЩЁ КРУГ"),
                (loop(mode="once"), ["a"], 5, 500, "ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ"), (loop(["a"], mode="once"), ["a"], 5, 500, "ГОТОВО"), (loop(mode="once"), [], 5, 0, "ГОТОВО")):
            with self.subTest(rounds=data["rounds"], fixed=fixed, passed=passed, grown=grown):
                self.assertEqual(module.decide(data, fixed, passed, 5, grown)[0], verdict)


class Path_(Case):
    def test_short_and_full(self):
        self.project(**{"notes.md": "old\n"})
        for text, name, short in (("x = 1\n", "a.py", True), ("DELETE FROM users\n", "a.py", False), ("author = 1\n", "a.py", True), ("about the token and the password\n", "notes.md", True),
                                  ("x = 1\n", "auth.py", False), ("".join(f"v{i} = 1\n" for i in range(101)), "a.py", False), ("".join(f"v{i} = 1\n" for i in range(101)), "tests/test_a.py", True)):
            with self.subTest(name=name, text=text[:20]):
                self.git("checkout", "-q", ".")
                self.git("clean", "-qfd")
                self.put(name, text)
                self.start()
                self.assertIn("Путь: короткий" if short else "Путь: полный", self.said)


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

    def test_waiting_ends_after_the_reset(self):
        self.plan(five=100, reset=time.time() + 1)
        said = self.call("limits", "--wait")
        self.assertIn("израсходован на 0 %", said)

    def test_a_review_that_did_not_happen_is_not_a_clean_one(self):
        run = self.ready()
        for plan, code, word in (({"error": "stream disconnected"}, 3, "stream disconnected"), ({"error": "You've hit your usage limit"}, 4, "usage limit"), ({"commands": 0}, 3, "не открыв ни одного файла")):
            self.plan(**plan)
            self.assertIn(word, self.call("review", run, code=code))
        self.assertIn("ещё не было ревью", self.call("close", run, "--scenarios", "1/1", code=1))
        self.plan(five=None)                                      # limits unknown: go on
        self.assertIn("узнать не удалось", self.call("review", run))
        self.assertFalse((run / "copies/codex").exists())


class Memory(Case):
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
