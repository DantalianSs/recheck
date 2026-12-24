"""Checks of the helper script with a stand-in for Codex: python3 -m unittest discover tests

No network, no real Codex, nothing outside temporary folders.
"""
import base64
import importlib.util
import json
import os
import random
import re
import shutil
import string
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


def script():
    """The script itself as a module."""
    spec = importlib.util.spec_from_file_location("recheck", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(module)
    return module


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

    def commit(self, *arguments, cwd=None):
        self.git("add", "-A", "-f", cwd=cwd)
        self.git("commit", "-qm", "more", *arguments, cwd=cwd)

    def bare(self, critical="нет", more="", **files):
        """A folder without git."""
        self.put("AGENTS.md", PROFILE.format(critical=critical, more=more))
        for name, text in files.items():
            self.put(name, text)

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
        done = subprocess.run([sys.executable, str(SCRIPT), *map(str, arguments)], cwd=cwd or self.root, env=self.env, capture_output=True, text=True, errors="surrogateescape", timeout=30)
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

    def files(self):
        return [f for f in self.seen()["files"] if not f.startswith(".reviewer")]

    def line(self, words):
        """The line of the last start that begins with these words."""
        return next((line for line in self.said.splitlines() if line.startswith(words)), "")

    def tools(self, home, *folders, place="/nowhere"):
        code = f"import importlib.util as u,json,pathlib; s=u.spec_from_file_location('r',{str(SCRIPT)!r}); m=u.module_from_spec(s); s.loader.exec_module(m); print(json.dumps(m.tools(pathlib.Path({str(place)!r}), pathlib.Path({str(home / 'work/mine')!r}))))"
        done = subprocess.run([sys.executable, "-c", code], env={**self.env, "RECHECK_CODEX": "codex", "HOME": str(home), "PATH": ":".join(str(home / f) for f in folders)}, capture_output=True, text=True)
        return [p[len(str(home)):] for p in json.loads(done.stdout)]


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
        (self.box / "link").symlink_to(self.root)
        for home in (self.root, self.box / "link"):
            self.env["HOME"] = str(home)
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
                  ".docker/config.json.bak", "secrets/prod.sql.gz", ".env.example.old"]
        plain = ["secrets/manager.py", "src/credentials/service.py", "credentials.py", "keyboard.json", ".env.sample", "cookies.py", "cookies-policy.html", "web data.py", "session.py", "sql.db.py", "auth.py.orig", "notes.old", "changelog.1.gz", "libkey.so.1", "storage/framework/state/x.json", "schema.sqlite.sql"]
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
        (self.root / "pers/hidden.py").chmod(0)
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
        (self.root / "node_modules").symlink_to(self.root / "saved")
        self.commit()
        self.git("rm", "-q", "--cached", "saved/.env")
        self.put(".venv/pyvenv.cfg", "home = /usr/bin\n")
        (self.root / ".venv/bin").symlink_to(self.root / "scripts")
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
        self.start("--hide", "ignored", "./nothing/**/*.py")
        self.assertIn("проверь написание: nothing/**/*.py", self.said)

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

    def test_a_copied_environment_belongs_to_the_copy(self):
        self.project(**{".gitignore": ".venv\n", "src/pkg/__init__.py": "where = __file__\n", "scripts/tool": "original\n"})
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.root / ".venv")], check=True)
        site = next((self.root / ".venv/lib").glob("python*/site-packages"))
        (site / "pkg.pth").write_text(f"{self.root}/src\n{self.root}-common/src\n")
        (self.root / ".venv/bin/run").write_text(f"#!{self.root}/.venv/bin/python\nimport pkg; print(pkg.where)\n")
        (self.root / ".venv/bin/run").chmod(0o755)
        (self.root / "scripts/tool").write_text(f"#!{self.root}/.venv/bin/python\n")
        (self.root / ".venv/bin/tool").symlink_to(self.root / "scripts/tool")
        self.put("new.py")
        run = self.start()
        self.call("prepare", run, "opus")
        place = run / "copies/opus"
        self.assertEqual(subprocess.run([str(place / ".venv/bin/run")], capture_output=True, text=True).stdout.strip(), str(place / "src/pkg/__init__.py"))
        self.assertIn(f"{self.root}-common/src", next(place.glob(".venv/lib/python*/site-packages/pkg.pth")).read_text())
        self.assertEqual((self.root / "scripts/tool").read_text(), f"#!{self.root}/.venv/bin/python\n")
        self.assertEqual(os.readlink(place / ".venv/bin/tool"), str(place / "scripts/tool"))

    def test_a_link_into_the_project_leads_into_the_copy(self):
        self.project(**{"real/a.txt": "original\n"})
        (self.root / "link").symlink_to(self.root / "real")
        (self.root / ".reviewer").symlink_to(self.root)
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

    def program(self, home, name, *beside):
        for one in (name, *beside):
            (home / one).parent.mkdir(parents=True, exist_ok=True)
            (home / one).write_text("#!/bin/sh\n")
        (home / name).chmod(0o755)

    def test_programs_open_only_themselves(self):
        home = self.box / "home"
        self.program(home, ".local/bin/uv", ".local/lib/python3.12/site-packages/x.py")     # ~/.local holds keys as well
        self.program(home, ".local/share/pnpm/pnpm")
        self.program(home, ".nvm/versions/node/v1/bin/node", ".nvm/versions/node/v1/lib/node_modules/npm/index.js")
        self.program(home, "bin/php")
        self.assertEqual(self.tools(home, ".local/bin", ".local/share/pnpm", ".nvm/versions/node/v1/bin", "bin"), ["/.local/bin/uv", "/.local/share/pnpm/pnpm", "/.nvm/versions/node/v1", "/bin/php"])

    def test_an_installed_program_is_open_as_a_whole_and_a_project_is_not(self):
        for name, beside, expected in (("miniconda3/bin/python3", "miniconda3/lib/python3.12/os.py", ["/miniconda3"]), (".pyenv/shims/python3", ".pyenv/libexec/pyenv", ["/.pyenv"]),
                                       ("work/other/bin/node", "work/other/config.py", ["/work/other/bin/node"]),
                                       ("work/tool/bin/python3", "work/tool/pyvenv.cfg", ["/work/tool/bin", "/work/tool/lib", "/work/tool/pyvenv.cfg"])):
            with self.subTest(name=name):
                home = self.box / name.replace("/", "-")
                self.program(home, name, beside)
                self.assertEqual(self.tools(home, os.path.dirname(name)), expected)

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

    def test_codex_itself_is_open(self):                           # it starts itself once more inside the sandbox
        home = self.box / "home"
        self.program(home, ".npm-global/lib/node_modules/@openai/codex/bin/codex.js")
        (home / ".npm-global/bin").mkdir()
        (home / ".npm-global/bin/codex").symlink_to("../lib/node_modules/@openai/codex/bin/codex.js")
        self.assertIn("/.npm-global/lib/node_modules", self.tools(home, ".npm-global/bin"))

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
        self.assertEqual((place / ".venv/lib/python3.12/site-packages/own/config.py").stat().st_mode & 0o555, 0o555)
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

    def test_no_text_makes_the_search_hang(self):
        self.project(**{"words.txt": "key" * 150_000 + "=", "rows.json": "[" + '{"key":"a","value":1},' * 60_000 + "]\n", "pairs.txt": "key=" * 100_000 + "?\n" + "key=aaaaaaaaaaaaaaaa&" * 20_000 + "?\n", "begins.txt": ("-----BEGIN " + "PRIVATE KEY-----\n") * 5000 + "Name: a: B: c: D: e\n" * 5000, "urls.txt": "".join(f"db://a:{word * 60}!@\n" for word in ("пароль", "my", "password", "x", "__"))})
        self.put("new.py")
        self.start()                                              # "call" gives every command half a minute

    def test_a_failed_search_for_keys_is_not_silent(self):
        self.project()
        self.put("new.py")
        folder = self.box / "broken"
        folder.mkdir()
        self.env["PATH"], real = f"{folder}:{self.env['PATH']}", shutil.which("git")
        for end in ("exit 128", "kill -KILL $$"):
            (folder / "git").write_text(f"#!/bin/sh\nfor a in \"$@\"; do [ \"$a\" = grep ] && {end}; done\nexec {real} \"$@\"\n")
            (folder / "git").chmod(0o755)
            self.assertIn("Поиск ключей", self.call("start", code=1))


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
        (self.root / "src").symlink_to(self.box / "outside")
        self.call("undo", run, "src/a.py")
        self.assertEqual(((self.root / "src/a.py").read_text(), (self.box / "outside/a.py").read_text()), ("a = 1\n", "of another project\n"))
        self.assertIn(f"{run}/undone", self.call("finish", run))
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
        odd = os.fsencode(self.root) + b"/\xef\xf0\xe8.php"
        Path(os.fsdecode(odd)).write_bytes("// привет\n".encode("cp1251"))
        run = self.start("--loop")
        self.call("review", run)
        self.call("snap", run)
        Path(os.fsdecode(odd)).write_bytes("// пока\n".encode("cp1251"))
        for command in (("diff", run), ("close", run, "--scenarios", "1/1", "--fixed", os.fsdecode(odd) + "::x"), ("review", run), ("status", run)):
            self.call(*command)

    def test_an_unreadable_change_is_not_a_clean_one(self):
        self.project(**{"config.py": "old = 1\n"})
        self.put("new.py")
        run = self.start("--loop")
        self.call("review", run)
        self.put("config.py", "old = 2\n")
        (self.root / "config.py").chmod(0)
        self.assertIn("Снимок кода не получился", self.call("close", run, "--scenarios", "1/1", code=1))

    def test_a_folder_nobody_can_write_to_does_not_stay(self):
        self.project()
        self.put("new.py")
        run = self.start()
        for name in ("opus", "judge"):
            self.call("prepare", run, name)
            (run / f"copies/{name}/closed").mkdir()
            (run / f"copies/{name}/closed/a").write_text("a")
            (run / f"copies/{name}/closed").chmod(0o555)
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
        for name in ("paths", "attempts", "tried", "prepared", "coded", "shown", "asked"):
            del former[name]
        (run / "run.json").write_text(json.dumps({**former, "rounds": [{"fixed": ["app.py::y"], "scenarios": "1/1", "verdict": "ЕЩЁ КРУГ"}]}))
        self.call("undo", run, "app.py")
        self.assertIn("return sum(a)", (self.root / "app.py").read_text())
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))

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
        self.call("prepare", run, "opus")
        self.call("reviewed", run, "opus", "--findings", 0)
        self.assertIn("ГОТОВО", self.call("close", run, "--scenarios", "1/1"))

    def test_rules_of_the_decision(self):
        module = script()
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
                                  ("if user.is_authorized: pass\n", "a.py", False), ("raise Unauthorized()\n", "a.py", False), ("authors = author.authority\n", "a.py", True), ("run('UPDATE users\n  SET admin = 1')\n", "a.py", False), ("  SET credits = credits - 2\n", "a.py", False), ("names = set()\n", "a.py", True),
                                  ("os.remove(path)\n", "a.py", False), ("User.objects.all().delete()\n", "a.py", False), ("x = 1\n", "auth.py", False), ("".join(f"v{i} = 1\n" for i in range(101)), "a.py", False), ("".join(f"v{i} = 1\n" for i in range(101)), "tests/test_a.py", True)):
            with self.subTest(name=name, text=text[:20]):
                self.git("checkout", "-q", ".")
                self.git("clean", "-qfd")
                self.put(name, text)
                self.start()
                self.assertIn("Путь: короткий" if short else "Путь: полный", self.said)

    def test_deleted_code_counts_as_well(self):
        self.project(**{"big.py": "".join(f"v{i} = {i}\n" for i in range(150))})
        (self.root / "big.py").unlink()
        self.start()
        self.assertIn("Изменение: 150 строк", self.said)
        self.assertIn("Путь: полный", self.said)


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
        self.plan(exit=1, output="bwrap: execvp codex: No such file or directory")
        self.assertIn("bwrap: execvp codex", self.call("review", run, code=3))
        for odd in ([{}], {}, "none"):
            self.plan(findings=odd)
            self.call("review", run, code=3)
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
