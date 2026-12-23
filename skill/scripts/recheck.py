#!/usr/bin/env python3
"""Helper of the recheck skill: snapshots, the closed copy for the reviewer, the Codex run, limits, the decision of the loop.

  recheck.py start [--loop] [--base REF] [--paths P...] [--files F...] [--hide GLOB...]
  recheck.py review RUN            copy the project, run Codex on it, print the findings
  recheck.py prepare RUN NAME      only the copy and the task text, for a reviewer or a judge that is not Codex
  recheck.py reviewed RUN NAME --findings N           that reviewer has finished: count it as a review of this round
  recheck.py snap RUN              remember the code before a fix
  recheck.py undo RUN FILE...      put these files back as they were at the last snap
  recheck.py reject RUN --place P --what W --why Y    remember a dropped finding for three rounds
  recheck.py cause RUN --place P --what W             remember a proven cause, to notice the same mistake next time
  recheck.py diff RUN              all fixes since the start
  recheck.py close RUN --scenarios PASSED/TOTAL [--fixed FILE::FUNCTION ...]   end of a round: what next
  recheck.py status RUN            where the run stands (read it again after the conversation was compacted)
  recheck.py limits [--wait]       what is left of the Codex limits; --wait sleeps until the five-hour window resets
  recheck.py finish RUN            delete the copies and the trial files, keep the log

The project itself is only read, except for "undo". Everything is kept in ~/.local/state/recheck, outside the project.
Exit codes: 0 fine, 1 mistake in the call, 3 the review did not happen, 4 the five-hour limit is used up, 5 the weekly one.
"""
import argparse
import collections
import contextlib
import datetime
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("RECHECK_STATE") or Path.home() / ".local/state/recheck")
CODEX = os.environ.get("RECHECK_CODEX", "codex")
MODEL, EFFORT = os.environ.get("RECHECK_MODEL", "gpt-6.3-astra"), os.environ.get("RECHECK_EFFORT", "high")
TITLE = "Профиль для ревью"                       # the section where a project tells about itself

ROUNDS = 3               # the loop stops after this many rounds,
SAME_PLACE = 3           # at this fix of one and the same place,
GROWTH_FROM = 100        # or when the fixes are longer than the task; below this many lines they are not compared
SMALL = 100              # lines of code: up to here a change goes the short way, if nothing delicate is touched
ATTEMPTS = 2             # how many times a round may be sent back because a scenario fails
REJECT_ROUNDS = 3        # for how many rounds a dropped finding is remembered
WEEK_LOW = 90            # per cent of the week used: time to warn
MINUTES = 90             # a review that takes longer is broken
COPY_LIMIT_MB = 2000     # more dependencies than this are not copied

# Never reaches the reviewer, whether git tracks it or not: keys, passwords and anything that is already signed in somewhere.
SECRET = [".env", ".env.*", "*.env", "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml", "auth.json", "token.json", "client_secret*.json", "*credentials*.json", "*service*account*.json",
          "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.ppk", "*.ovpn", "*.kdbx", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
          ".npmrc", ".netrc", ".pypirc", ".pgpass", ".my.cnf", ".htpasswd", ".git-credentials", "*.tfstate", "*.tfstate.*",
          "*.har", "*storage*state*.json", "cookies*.json", "cookies*.txt", "*.session", "*.session-journal", "*.sqlite", "*.sqlite3", "*.db"]
SECRET_OK = [".env.example", ".env.sample"]
# How the author came to the solution: the reviewer judges the code, not the reasons.
REASONS = ["docs/records", "docs/records.md", "docs/plan.md", "docs/decisions*", "docs/adr", "DECISIONS*.md", "PLAN*.md", ".claude/plans", "CLAUDE.local.md"]
# Files of these kinds that git does not track are somebody's pictures and papers, not code.
PERSONAL = "jpg jpeg png heic webp gif pdf mp3 ogg wav m4a mp4 mov avi xls xlsx ods csv tsv doc docx odt ppt pptx odp eml mbox mht mhtml zip gz tgz tar 7z rar dump bak log".split()
DEPENDENCIES = ["node_modules", "vendor", ".venv", "venv"]
NOT_CODE = re.compile(r"(^|/)(tests?|__tests__|spec|fixtures?|e2e)(/|$)|(\.|_|-)(test|spec)\.\w+$|(^|/)test_[^/]+$|\.(md|txt|lock|snap|svg|json|csv)$|(^|/)pnpm-lock\.yaml$")
# Money, data, access: a change that touches these never takes the short way.
DELICATE = re.compile(r"migrat|drop\s+(table|column|index)|delete\s+from|truncate|unlink|rmtree|rm\s+-|passw|token|secret|auth(?!or)|permission|payment|balance|price|amount|refund|invoice"
                      r"|деньг|сумм|оплат|баланс|парол|доступ", re.I)


def fail(text, code=1):
    print(text, file=sys.stderr)
    sys.exit(code)


def out(*command, cwd=None, env=None, check=True, data=None):
    done = subprocess.run(command, cwd=cwd, env={**os.environ, **(env or {})}, input=data, capture_output=True, text=True, errors="surrogateescape")
    if check and done.returncode:
        fail(f"{' '.join(map(str, command[:6]))}…: {done.stderr.strip()[:600]}")
    return done.stdout


def read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def parse(text):
    try:
        return json.loads(text)
    except ValueError:
        return {}


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", errors="surrogateescape")


def brief(names, most=12):
    """Names for a person: whole folders once there are too many files."""
    if len(names) > most:
        folders = collections.Counter(n.split("/", 1)[0] + "/" if "/" in n else n for n in names)
        names = [f"{n} ({count})" if n.endswith("/") else n for n, count in folders.items()]
    return ", ".join(names[:2 * most]) + (" …" if len(names) > 2 * most else "")


# ---------------------------------------------------------------- snapshots of the code

class Shadow:
    """Keeps every state of the code in a git repository of its own. The .git of the project is only read."""

    def __init__(self, run):
        self.run, self.root, self.git = run, Path(run.data["root"]), run.path / "shadow.git"

    def call(self, *arguments, tree=None, index=None, data=None):
        env = {"GIT_DIR": str(self.git), "GIT_WORK_TREE": str(tree or self.root), **({"GIT_INDEX_FILE": str(index)} if index else {})}
        return out("git", *arguments, cwd=tree or self.root, env=env, data=data).strip("\n")

    def create(self, seed):
        out("git", "init", "-q", "--bare", str(self.git))
        out("git", "--git-dir", str(self.git), "config", "core.bare", "false")
        any_case = lambda pattern: "".join(f"[{c}{c.upper()}]" if c.isalpha() else c for c in pattern)
        ignore = [*DEPENDENCIES, "__pycache__", ".cache", *(any_case(p) for p in ["*." + kind for kind in PERSONAL] + SECRET), *("!" + name for name in SECRET_OK)]
        (self.git / "info").mkdir(exist_ok=True)
        if seed:                                                  # borrow the objects of the project, copy nothing
            objects, own = (Path(out("git", "rev-parse", "--path-format=absolute", "--git-path", name, cwd=self.root).strip()) for name in ("objects", "info/exclude"))
            (self.git / "objects/info").mkdir(exist_ok=True)
            (self.git / "objects/info/alternates").write_text(f"{objects}\n")
            ignore += own.read_text(errors="replace").splitlines() if own.exists() else []
        (self.git / "info/exclude").write_text("\n".join(ignore) + "\n")
        if seed:
            self.call("read-tree", seed)                          # what git tracks stays in, even if it is ignored or looks private

    def take(self):
        done = subprocess.run(["git", "add", "-A", "--ignore-errors", "--", *self.run.data["scope"]], cwd=self.root, capture_output=True, text=True, errors="replace",
                              env={**os.environ, "LC_ALL": "C", "GIT_DIR": str(self.git), "GIT_WORK_TREE": str(self.root)})
        if done.returncode > 1:                                   # going on with the old snapshot would hide the newest changes
            fail(f"Снимок кода не получился: {done.stderr.strip()[-600:]}")
        unread = [line for line in done.stderr.splitlines() if line.startswith("error:")]
        if unread:
            print(f"Не всё прочиталось: {'; '.join(unread)[:300]}")
        return self.call("write-tree")

    def files(self, tree):
        return [n for n in self.call("ls-tree", "-r", "--name-only", "-z", tree).split("\0") if n]

    def diff(self, *arguments):
        return self.call("diff", "--no-ext-diff", "--no-color", "--no-renames", *arguments)

    def names(self, before, after):
        return [n for n in self.diff("--name-only", "-z", before, after).split("\0") if n]

    def lines(self, before, after):
        """Added lines of real code: tests, documents and data do not count."""
        rows = [row.split("\t", 2) for row in self.diff("--numstat", "-z", before, after).split("\0") if row]
        return sum(int(added) for added, _, name in rows if added != "-" and not NOT_CODE.search(name))

    def mix(self, tree, source, names):
        """The state "tree" where these files look as they do in "source"; without a source, as if they had never been there."""
        rows = {row.split("\t", 1)[1]: row for row in self.call("ls-tree", "-r", "-z", source).split("\0") if row} if source else {}
        index = self.git / "mix.index"
        self.call("read-tree", tree, index=index)
        self.call("update-index", "-z", "--index-info", index=index, data="".join(rows.get(n, f"0 {'0' * 40}\t{n}") + "\0" for n in names))
        return self.call("write-tree", index=index)

    def export(self, tree, target, hide):
        """Write a state of the code into a folder. Returns how many files were left out."""
        closed, index = [n for n in self.files(tree) if hidden(n, hide)], self.git / "export.index"
        self.call("read-tree", self.mix(tree, None, closed), index=index)
        self.call("checkout-index", "-a", "-f", tree=target, index=index)
        return len(closed)


def hidden(name, extra=()):
    base = name.rsplit("/", 1)[-1]
    if base not in SECRET_OK and any(fnmatch.fnmatch(base.lower(), p) for p in SECRET):
        return True
    return any(covers(p, name) for p in [*REASONS, *extra])


def covers(pattern, name):
    pattern = pattern.strip("/")                                  # "samples", "samples/" and "samples/*" all mean everything below
    return any(fnmatch.fnmatch("/" + name, p) for p in ("*/" + pattern, "*/" + pattern + "/*"))


# ---------------------------------------------------------------- a run and its memory

class Run:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        if not (self.path / "run.json").exists():
            fail(f"Нет такого запуска: {path}. Начни с «recheck.py start».")
        self.data = read(self.path / "run.json")
        self.shadow = Shadow(self)

    @contextlib.contextmanager
    def change(self):
        """One writer at a time: in the first round of a critical project two reviewers work side by side."""
        with (self.project / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.data = read(self.path / "run.json")
            yield self.data
            write(self.path / "run.json", self.data)

    def log(self, text):
        with (self.path / "log.md").open("a", encoding="utf-8", errors="replace") as file:
            file.write(f"- {datetime.datetime.now():%d.%m %H:%M} {text}\n")

    @property
    def round(self):                                              # the one that is open now
        return len(self.data["rounds"]) + 1

    @property
    def project(self):                                            # shared by all runs in this project
        return self.path.parent.parent


def profile(root, project):
    """The project's own words about itself: from AGENTS.md or, for other people's repositories, from our folder."""
    for path in (root / "AGENTS.md", project / "profile.md"):
        text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        found = re.search(rf"^#+ {TITLE}\s*\n(.*?)(?=^#|\Z)", text, re.S | re.M)
        if found:
            return found[1].strip()
    return ""


def about(text, name):
    found = re.search(rf"{name}[^:\n]*:(?:\*\*)?[ \t]*(.+)", text, re.I)
    return found[1].strip() if found else ""


def boundary(root, given):
    """The commit before the task: where this branch left the main one."""
    if given:
        return out("git", "rev-parse", "--verify", given + "^{commit}", cwd=root).strip()
    for main in ("origin/HEAD", "origin/main", "origin/master", "main", "master", "HEAD"):
        if out("git", "rev-parse", "-q", "--verify", main, cwd=root, check=False).strip():
            return (out("git", "merge-base", "HEAD", main, cwd=root, check=False) or out("git", "rev-parse", "HEAD", cwd=root)).strip()


def start(given):
    here = Path.cwd()
    top = out("git", "rev-parse", "--show-toplevel", cwd=here, check=False).strip()
    root = Path(top) if top else here
    if root == Path.home() or root in Path.home().parents:
        fail("Это домашняя папка, в ней лежит и личное. Запусти из папки проекта.")
    files, paths = ([os.path.relpath(here / n, root) for n in names or []] for names in (given.files, given.paths))
    wrong = [n for n in files + paths if n.startswith("..")] + [n for n in files if not (root / n).exists()]
    if wrong:
        fail(f"Нет в проекте: {', '.join(wrong)}")
    head = top and out("git", "rev-parse", "-q", "--verify", "HEAD", cwd=root, check=False).strip()
    if not head and not files:
        fail("Истории git здесь нет, поэтому изменение не видно. Перечисли, что проверяем: --files A B")
    if not top and "." in files:
        fail("Здесь нет git, и рядом с кодом может лежать личное. Перечисли файлы по именам: в копию попадёт только названное.")
    project = STATE / (re.sub(r"[^\w.-]+", "-", root.name) + "-" + hashlib.sha256(str(root).encode()).hexdigest()[:6])
    known = profile(root, project)
    where, critical = about(known, "Где работает"), re.match(r"(да|нет)\b", about(known, "Критичный"), re.I)
    if not where or not critical:
        project.mkdir(mode=0o700, parents=True, exist_ok=True)
        fail(f"{'В профиле проекта нет строк «Где работает…» и «Критичный: да» или «нет»' if known else 'Нет профиля проекта'}. Составь его по stages/1-review.md, покажи пользователю и запиши "
             f"в {root}/AGENTS.md, а для чужого или рабочего репозитория в {project}/profile.md. Потом начни снова.")
    critical = critical[1].lower() == "да"
    for old in (project / "runs").glob("*"):                      # an abandoned run may leave gigabytes behind
        if time.time() - old.stat().st_mtime > 7 * 86400:
            sweep(old)

    path = project / "runs" / f"{datetime.datetime.now():%m%d-%H%M%S-%f}"
    path.mkdir(mode=0o700, parents=True)
    (path / "tmp").mkdir()
    hide = [p.strip(" `") for p in about(known, "Закрыть от проверяющего").split(",") if p.strip(" `")] + given.hide
    write(path / "run.json", {"root": str(root), "mode": "loop" if given.loop else "once", "critical": critical, "where": where, "hide": hide,
                              "scope": ["."] if top else [":(literal)" + n for n in files], "reviews": [], "rounds": [], "attempts": 0, "prepared": {}})
    run = Run(path)
    base = head and not files and boundary(root, given.base)
    run.shadow.create(base or head)
    now = run.shadow.take()
    everything = set(run.shadow.files(now))
    ours = lambda name, places: any(p == "." or name == p or name.startswith(p + "/") for p in places)
    if base:
        before = run.shadow.call("rev-parse", base + "^{tree}")
        changed = run.shadow.names(before, now)
        if paths:                                                 # somebody else's edits in the same folder are not ours to check
            before = run.shadow.mix(before, now, [n for n in changed if not ours(n, paths)])
            changed = [n for n in changed if ours(n, paths)]
    else:
        changed = sorted(n for n in everything if ours(n, files))
        before = run.shadow.mix(now, None, changed)
    changed = [n for n in changed if not hidden(n, hide)]
    if not changed:
        shutil.rmtree(path)
        fail("Проверять нечего: изменений нет или все они закрыты от проверяющего. Если задача уже в основной ветке, укажи коммит до неё: --base КОММИТ")
    code = [":(literal)" + n for n in changed if not NOT_CODE.search(n)]
    text = run.shadow.diff("-U0", before, now, "--", *code) if code else ""
    delicate = sorted({m[0].lower() for line in text.splitlines() if line[:1] in "+-" for m in DELICATE.finditer(line)})
    size = run.shadow.lines(before, now)
    reasons = ["критичный проект"] * critical + [f"больше {SMALL} строк"] * (size > SMALL) + ["задето: " + ", ".join(delicate[:6])] * bool(delicate)
    with run.change() as data:
        data.update(before=before, first=now, snap=now, size=size, short=not reasons)
    run.log(f"начало: {'цикл' if given.loop else 'один раз'}, {size} строк кода, файлов {len(changed)}, путь {'полный' if reasons else 'короткий'}")

    print(f"Запуск: {path}\nИзменение: {size} строк кода. Файлы: {brief(changed)}")
    print(f"Путь: полный ({'; '.join(reasons)})" if reasons else "Путь: короткий")
    tracked = set(out("git", "ls-files", "-z", cwd=root).split("\0")) if top else set()
    extra = sorted(n for n in everything - tracked if not hidden(n, hide))
    if extra:
        print(f"Проверяющий увидит и то, чего нет в git: {brief(extra)}. Лишнее закрой: начни снова с --hide")
    others = out("git", "ls-files", "--others", "--exclude-standard", "-z", cwd=root).split("\0") if top else []
    private = sorted({n for n in [*others, *files] if n and not n.endswith("/") and n not in everything and (root / n).is_file()})
    if private:
        print(f"Закрыто, потому что похоже на личное или секрет: {brief(private)}. Если это часть задачи, добавь в git")
    nested = [row.split("\t", 1)[1] for row in run.shadow.call("ls-tree", "-r", "-z", now).split("\0") if row.startswith("160000")]
    if nested:
        print(f"Вложенные репозитории в копию не войдут: {brief(nested)}")
    idle = [p for p in hide if not any(covers(p, n) for n in {*everything, *private}) and not any(root.glob(p.strip("/")))]
    if idle:
        print(f"Эти шаблоны ничего не закрыли, проверь написание: {', '.join(idle)}")
    print(f"Профиль проекта:\n{known}\n\nДо ревью запиши:\n  {path}/request.md    что просил пользователь, его словами\n  {path}/scenarios.md  что должно работать\nПробные файлы держи в {path}/tmp: finish удалит их сам.")


def sweep(path):
    for part in ("copies", "shadow.git", "tmp"):
        shutil.rmtree(path / part, ignore_errors=True)


# ---------------------------------------------------------------- the copy and the task for a reviewer

WIDE = "Ошибка была и до этого изменения — тоже назови её и отметь это."
NARROW = "Сообщай только об ошибках, которые внесло само изменение, и о тех, которые оно пыталось убрать и не убрало. Остальные ошибки вокруг, даже настоящие, здесь не нужны."


def prepare(run, name):
    """A folder with the code before and after as two commits. No history, no secrets, no reasons of the author."""
    for wanted in ("request.md", "scenarios.md"):
        if not (run.path / wanted).exists() or not (run.path / wanted).read_text(encoding="utf-8").strip():
            fail(f"Нет файла {run.path}/{wanted}: запиши его до ревью.")
    with run.change() as data:
        now = run.shadow.take()
        last = [r["tree"] for r in data["reviews"] if r["round"] == run.round - 1]
        before = last[0] if last else data["before"]              # from the second round on only the fixes are looked at
        if not run.shadow.names(before, now):
            fail("С прошлого ревью код не изменился: смотреть нечего.")
        data["prepared"][name] = now
        place = run.path / "copies" / name
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir(parents=True)
        env = {"GIT_CONFIG_GLOBAL": "/dev/null", **{f"GIT_{who}_{what}": "a@a" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}
        out("git", "init", "-q", cwd=place, env=env)
        (place / ".git/info").mkdir(exist_ok=True)
        (place / ".git/info/exclude").write_text("\n".join([*DEPENDENCIES, ".reviewer"]) + "\n")
        for title, tree in (("before", before), ("after", now)):
            for item in place.iterdir():
                if item.name != ".git":
                    shutil.rmtree(item) if item.is_dir() and not item.is_symlink() else item.unlink()
            closed = run.shadow.export(tree, place, data["hide"])
            out("git", "add", "-A", "-f", cwd=place, env=env)
            out("git", "commit", "-q", "--allow-empty", "-m", title, cwd=place, env=env)
    for folder in ("tmp", "home"):
        (place / ".reviewer" / folder).mkdir(parents=True)
    skipped = dependencies(Path(data["root"]), place)
    text = (SKILL / "prompts/review.md").read_text(encoding="utf-8").replace("{where}", data["where"]).replace("{scope}", NARROW if last else WIDE).replace("{request}", (run.path / "request.md").read_text(encoding="utf-8").strip())
    if skipped:
        text += f"\nЗависимости не скопированы ({skipped}), поэтому часть тестов может не запуститься: это не ошибка проекта.\n"
    (run.path / f"task-{name}.md").write_text(text, encoding="utf-8")
    return place, text, now, closed


def dependencies(root, place):
    """Tests need them, git does not know them. Copied, not linked: through a link a test could change the original."""
    names = " -o ".join(f"-name {d}" for d in DEPENDENCIES).split()
    found = [Path(p) for p in out("find", str(root), "-maxdepth", "4", "(", *names, ")", "-prune", "-print0", check=False).split("\0") if p]
    here = lambda folder: place / folder.relative_to(root)
    found = [f for f in found if f.is_dir() and not here(f).exists() and here(f.parent).is_dir() and any(here(f.parent).iterdir())]     # empty: a nested repository, not ours
    size = sum(int(row.split()[0]) for row in out("du", "-smD", *map(str, found), check=False).splitlines()) if found else 0
    if size > COPY_LIMIT_MB:
        return f"{size} МБ"
    for folder in found:
        out("cp", "-a", os.path.realpath(folder), str(here(folder)), check=False)
    return ""


# ---------------------------------------------------------------- Codex

def limits():
    """What is left, asked from Codex itself. Costs nothing: the model is not called."""
    try:
        process = subprocess.Popen([CODEX, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    try:
        for message in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "recheck", "version": "1"}}}, {"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"}):
            process.stdin.write(json.dumps(message).encode() + b"\n")
        process.stdin.flush()
        rest, end = b"", time.time() + 25
        while time.time() < end:
            if not select.select([process.stdout], [], [], 1)[0]:
                continue
            part = os.read(process.stdout.fileno(), 65536)        # not readline: it keeps further lines where select does not see them
            if not part:
                return None
            *lines, rest = (rest + part).split(b"\n")
            for line in lines:
                answer = parse(line)
                if answer.get("id") == 2:
                    result = answer.get("result") or {}
                    windows = result.get("rateLimits") or {}
                    return {"five": windows.get("primary") or {}, "week": windows.get("secondary") or {}, "resets": (result.get("rateLimitResetCredits") or {}).get("availableCount") or 0}
    except OSError:
        return None
    finally:
        process.kill()
        process.wait()
    return None


def explain(left):
    if not left or not left["five"] and not left["week"]:
        return "Лимиты Codex узнать не удалось.", 0
    parts, code = [], 0
    for window, title, number in (("five", "пятичасовой", 4), ("week", "недельный", 5)):
        used, reset = left[window].get("usedPercent"), left[window].get("resetsAt")
        if used is not None:
            parts.append(f"{title} израсходован на {used:g} %" + (f", сброс {datetime.datetime.fromtimestamp(reset):%d.%m в %H:%M}" if reset else ""))
            code = number if used >= 100 else code
    text = "Codex: " + "; ".join(parts) + "."
    if code:
        text += " Лимит кончился."
    elif (left["week"].get("usedPercent") or 0) >= WEEK_LOW:
        text += f" Недельного осталось меньше {100 - WEEK_LOW} %: предупреди пользователя."
    if left["resets"] and (code == 5 or "меньше" in text):
        text += f" Бесплатных сбросов: {left['resets']}."
    return text, code


def wait():
    left = limits()
    text, code = explain(left)
    if code == 4:
        print(text, flush=True)
        while (rest := (left["five"].get("resetsAt") or 0) + 2 - time.time()) > 0:
            time.sleep(min(rest, 10))                             # short steps: a long sleep does not count the time the laptop slept
        text, code = explain(limits())
    print(text)
    sys.exit(code)


def tools(place):
    """What may be read outside the copy: the programs themselves when they live in the home folder, and nothing around them."""
    home, allowed = Path.home(), set()
    found = [shutil.which(n) for n in ("node", "npm", "pnpm", "yarn", "bun", "deno", "php", "composer", "python3", "uv", "go", "ruby", "java")]
    found += [os.path.realpath(p) for name in (".venv", "venv") for p in [*place.glob(f"{name}/bin/python"), *place.glob(f"*/{name}/bin/python")]]
    for program in {Path(p) for f in found if f for p in (f, os.path.realpath(f))}:
        folder = program.parent.parent
        if home in program.parents and place not in program.parents:
            whole = program.parent.name == "bin" and home in folder.parents and folder.parent != home     # ~/.nvm/versions/node/v20, never ~/.local
            allowed.add(str(folder if whole else program))
    return sorted(allowed)


def codex(run, place, text):
    """Codex in its own closed sandbox: it sees the copy and the programs, has no network and gets none of our variables."""
    quote = lambda value: json.dumps(str(value), ensure_ascii=False)
    table = lambda rows: "{" + ",".join(f"{k}={v}" for k, v in rows.items()) + "}"
    own = {"HOME": place / ".reviewer/home", "TMPDIR": place / ".reviewer/tmp", "GIT_CONFIG_GLOBAL": "/dev/null", "LANG": "C.UTF-8"}
    readable, corepack = tools(place), Path.home() / ".cache/node/corepack"
    if corepack.is_dir():                                         # pnpm and yarn keep themselves here
        readable, own = [*readable, corepack], {**own, "COREPACK_HOME": corepack}
    files = {quote(":minimal"): '"read"', **{quote(p): '"read"' for p in readable}, quote(":workspace_roots"): '{"."="write"}'}
    settings = {"model_reasoning_effort": quote(EFFORT), "approval_policy": '"never"', "web_search": '"disabled"', "default_permissions": '"recheck"',
                "permissions.recheck": table({"filesystem": table(files)}), "shell_environment_policy.inherit": '"core"', "shell_environment_policy.set": table({k: quote(v) for k, v in own.items()})}
    base = run.path / f"codex-{run.round}"
    answer, events, errors = (base.with_name(base.name + end) for end in (".json", ".jsonl", ".err"))
    answer.unlink(missing_ok=True)
    command = ["timeout", "-k", "10", f"{MINUTES}m", CODEX, "exec", "--json", "--ephemeral", "--ignore-user-config", "--no-subagents", "--skip-git-repo-check", "-m", MODEL, "-C", str(place),
               *[part for key, value in settings.items() for part in ("-c", f"{key}={value}")], "--output-schema", str(SKILL / "prompts/findings.schema.json"), "-o", str(answer), "-"]
    with events.open("w", encoding="utf-8") as stream, errors.open("w", encoding="utf-8") as complaints:
        code = subprocess.run(command, input=text, stdout=stream, stderr=complaints, text=True).returncode
    commands, trouble = 0, f"нет ответа за {MINUTES} минут" if code == 124 else ""
    for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
        event = parse(line)
        commands += event.get("type") == "item.completed" and (event.get("item") or {}).get("type") == "command_execution"
        if event.get("type") in ("error", "turn.failed"):
            trouble = (event.get("error") or {}).get("message") or event.get("message") or trouble
    result = parse(answer.read_text(encoding="utf-8")) if answer.exists() and not code else {}
    if "findings" not in result:
        return None, commands, trouble or errors.read_text(encoding="utf-8", errors="replace").strip()[-400:] or "ответа нет или его не разобрать"
    return result, commands, ""


def review(run):
    still_open(run)
    text, code = explain(limits())
    print(text, flush=True)
    if code:
        run.log(f"ревью не начато. {text}")
        sys.exit(code)
    place, task, tree, closed = prepare(run, "codex")
    began = time.time()
    result, commands, trouble = codex(run, place, task)
    shutil.rmtree(place, ignore_errors=True)
    if result is not None and not commands:                       # "no findings" from somebody who opened nothing is not a review
        result, trouble = None, "Codex ответил, не открыв ни одного файла"
    if result is None:
        text, code = explain(limits())
        run.log(f"ревью круга {run.round} не состоялось: {trouble[:200]}")
        fail(f"Ревью не состоялось, это не «ошибок нет». Причина: {trouble}\n{text}", code or (4 if "usage limit" in trouble.lower() else 3))
    record(run, tree, f"{MODEL}, {EFFORT}", len(result["findings"]))
    print(f"Круг {run.round}, проверял {MODEL} ({EFFORT}): {(time.time() - began) / 60:.0f} мин, команд {commands}, закрыто от него файлов: {closed}.\n\n{show(result)}\n\nПолностью: {run.path}/codex-{run.round}.json")
    remind(run)


def still_open(run):
    if run.data["rounds"] and run.data["rounds"][-1]["verdict"] in ("ГОТОВО", "СТОП"):
        fail("Круги закончены. Новый запуск только по просьбе пользователя: start")


def show(result):
    rows = []
    for n, f in enumerate(result["findings"], 1):
        conditions = "; ".join(f"{c['what']} ({'обычное' if c['usual'] else 'редкое'})" for c in f["conditions"])
        rows.append(f"## {n}. {f['title']}\n- Где: {f['file']}:{f['line']} {f['function']}\n- Что происходит: {f['happens']}\n- Должно быть: {f['expected']}\n- Условия: {conditions or 'никаких'}\n- Вред: {f['harm']}"
                    f"\n- Доказательство ({'запуском' if f['proven_by_run'] else 'по строкам'}): {f['proof']}\n- Появилась: {'в этом изменении' if f['introduced_now'] else 'была раньше'}")
    return "\n\n".join(rows or ["Находок нет."]) + f"\n\nПроверено: {'; '.join(result['checked'])}\nНе проверено: {'; '.join(result['not_checked']) or 'всё проверено'}"


# ---------------------------------------------------------------- dropped findings, causes, the decision

def record(run, tree, who, findings):
    with run.change() as data:
        if all(r["round"] != run.round for r in data["reviews"]):  # a new round makes everything dropped before it one round older
            items = [{**i, "left": i["left"] - 1} for i in read(run.project / "rejected.json")]
            write(run.project / "rejected.json", [i for i in items if i["left"] >= 0])
        data["reviews"].append({"round": run.round, "tree": tree, "by": who, "findings": findings})
    run.log(f"круг {run.round}, проверял {who}: находок {findings}")


def remind(run):
    dropped, causes = read(run.project / "rejected.json"), [i for i in read(run.project / "causes.json") if i["run"] != run.path.name]
    if dropped:
        print("\nУже отброшено раньше. Повтор без нового сценария выбрасывай сразу и второй раз не записывай:")
        print("\n".join(f"- {i['place']}: {i['what']}. Причина: {i['why']}" for i in dropped))
    if causes:
        print("\nПричины прошлых ошибок в этом проекте. Если такая же есть и сейчас, предложи в отчёте урок:")
        print("\n".join(f"- {i['date']}, {i['place']}: {i['what']}" for i in causes[-20:]))


def remember(run, name, item):
    with run.change():
        items = read(run.project / name)
        if all((i["place"], i["what"], i.get("run")) != (item["place"], item["what"], item.get("run")) for i in items):    # saying it again does not make it live longer
            write(run.project / name, [*items, item])


def decide(data, fixed, passed, total, grown):
    """What next, from the numbers alone: this is a rule, not an opinion."""
    number, loop = len(data["rounds"]) + 1, data["mode"] == "loop"
    places = [p for r in data["rounds"] for p in r["fixed"]] + fixed
    often = sorted({p for p in places if places.count(p) >= SAME_PLACE})
    if passed < total and data["attempts"] < ATTEMPTS:
        return "ЧИНИТЬ", f"не проходят сценарии: {total - passed} из {total}. Это такая же находка: найди причину (этап 2), исправь (этап 3) и закрой круг снова"
    if passed < total:
        return "СТОП", f"сценарии не проходят и после {ATTEMPTS} попыток: {total - passed} из {total}"
    if not fixed:
        return "ГОТОВО", "все сценарии проходят, чинить больше нечего. Код больше не меняй"
    if not loop and number == 1:
        return "ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ", "их ещё никто не видел. " + ("Путь короткий, смотрит Codex: review" if data["short"] else "Путь полный, смотрит второй судья: prepare, потом reviewed")
    if not loop:
        return "ГОТОВО", "это одноразовая форма. Последние правки никто не смотрел, скажи об этом в отчёте. Код больше не меняй"
    if often:
        return "СТОП", f"в третий раз чинится одно и то же место: {', '.join(often)}"
    if grown > GROWTH_FROM and grown > data["size"]:
        return "СТОП", f"исправления добавили {grown} строк, а вся задача {data['size']}"
    if number >= ROUNDS:
        return "СТОП", f"прошло кругов: {number}, а чинить всё ещё есть что"
    return "ЕЩЁ КРУГ", "исправления ещё никто не видел: review"


def close(run, given):
    found = re.fullmatch(r"(\d+)/(\d+)", given.scenarios)
    if not found or not 0 <= int(found[1]) <= int(found[2]) or not int(found[2]):
        fail("Сценарии укажи так: --scenarios ПРОШЛО/ВСЕГО, например 5/5")
    with run.change() as data:
        number, mine = run.round, [r for r in data["reviews"] if r["round"] == run.round]
        if not mine:
            fail("В этом круге ещё не было ревью.")
        if data["critical"] and data["mode"] == "loop" and number == 1 and all(r["by"].startswith(MODEL) for r in mine):
            fail("Проект критичный: в первом круге кроме Codex смотрит и свежий Opus. Сначала prepare и reviewed.")
        now = run.shadow.take()
        grown = run.shadow.lines(data["first"], now)
        touched = [n for n in run.shadow.names(mine[0]["tree"], now) if not NOT_CODE.search(n)]
        if touched and not given.fixed:
            fail(f"Код после ревью изменился ({brief(touched)}), а --fixed пуст. Назови исправленные места или верни код как был.")
        verdict, why = decide(data, given.fixed, int(found[1]), int(found[2]), grown)
        if verdict == "ЧИНИТЬ":
            data["attempts"] += 1
        else:
            data["rounds"].append({"fixed": given.fixed, "scenarios": given.scenarios, "verdict": verdict})
            if data["scope"] != ["."]:                            # no git here: a file that was not named at the start is seen from the moment it is fixed
                data["scope"] += sorted({":(literal)" + n for n in (p.split("::")[0] for p in given.fixed) if (run.shadow.root / n).is_file()} - set(data["scope"]))
            data["attempts"] = 0
    run.log(f"круг {number}: сценарии {given.scenarios}, исправлено: {', '.join(given.fixed) or 'ничего'}. {verdict}: {why}")
    print(f"{verdict}: {why}.\nИсправления добавили {grown} строк кода, вся задача {data['size']}.")


def undo(run, names):
    with run.change() as data:
        root, was = Path(data["root"]), set(run.shadow.files(data["snap"]))
        names, now = [os.path.relpath(root / n, root) for n in names], set(run.shadow.files(run.shadow.take()))
        strange = [n for n in names if n not in was | now]
        if strange:                                               # never delete what we do not know: it may be the only copy
            fail(f"Этих файлов снимок не знает, верни их сам: {', '.join(strange)}")
        for name in names:
            if name in was:
                run.shadow.call("restore", "--source", data["snap"], "--worktree", "--", ":(literal)" + name)
            else:
                (root / name).unlink()
    run.log(f"возвращено как было: {', '.join(names)}")
    print(f"Возвращено: {', '.join(names)}")


def status(run):
    data = run.data
    print(f"{'Цикл' if data['mode'] == 'loop' else 'Один раз'}, путь {'короткий' if data['short'] else 'полный'}{', проект критичный' if data['critical'] else ''}. Проект: {data['root']}")
    print(f"Открыт круг {run.round}, ревью в нём: {sum(r['round'] == run.round for r in data['reviews'])}.\n\n{(run.path / 'log.md').read_text(encoding='utf-8')}")
    for name in ("request.md", "scenarios.md"):
        if (run.path / name).exists():
            print(f"--- {name}\n{(run.path / name).read_text(encoding='utf-8').strip()}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    p = commands.add_parser("start")
    p.add_argument("--loop", action="store_true")
    p.add_argument("--base")
    p.add_argument("--paths", nargs="+")
    p.add_argument("--files", nargs="+")
    p.add_argument("--hide", nargs="+", default=[])
    p = {name: commands.add_parser(name) for name in ("review", "prepare", "reviewed", "snap", "undo", "reject", "cause", "diff", "close", "status", "finish")}
    for one in p.values():
        one.add_argument("run")
    for name in ("prepare", "reviewed"):
        p[name].add_argument("name")
    p["reviewed"].add_argument("--findings", type=int, required=True)
    p["undo"].add_argument("file", nargs="+")
    for name, wanted in (("reject", ("place", "what", "why")), ("cause", ("place", "what"))):
        for word in wanted:
            p[name].add_argument("--" + word, required=True)
    p["close"].add_argument("--scenarios", required=True)
    p["close"].add_argument("--fixed", nargs="+", default=[])
    commands.add_parser("limits").add_argument("--wait", action="store_true")
    given = parser.parse_args()

    if given.command == "start":
        return start(given)
    if given.command == "limits":
        if given.wait:
            wait()
        text, code = explain(limits())
        print(text)
        sys.exit(code)
    run = Run(given.run)
    if given.command == "review":
        review(run)
    elif given.command == "prepare":
        place, _, _, closed = prepare(run, given.name)
        print(f"Копия: {place}\nЗадание: {run.path}/task-{given.name}.md\nЗакрыто файлов: {closed}")
    elif given.command == "reviewed":
        still_open(run)
        if given.name not in run.data["prepared"]:
            fail(f"Копии «{given.name}» не было: сначала prepare.")
        record(run, run.data["prepared"][given.name], given.name, given.findings)
        shutil.rmtree(run.path / "copies" / given.name, ignore_errors=True)
        remind(run)
    elif given.command == "snap":
        with run.change() as data:
            data["snap"] = run.shadow.take()
        print("Запомнено. Вернуть файл: undo")
    elif given.command == "undo":
        undo(run, given.file)
    elif given.command == "reject":
        remember(run, "rejected.json", {"place": given.place, "what": given.what, "why": given.why, "left": REJECT_ROUNDS})
        run.log(f"отброшено: {given.place}: {given.what}. Причина: {given.why}")
    elif given.command == "cause":
        remember(run, "causes.json", {"place": given.place, "what": given.what, "date": f"{datetime.date.today():%d.%m.%Y}", "run": run.path.name})
        run.log(f"причина: {given.place}: {given.what}")
    elif given.command == "diff":
        print(run.shadow.diff(run.data["first"], run.shadow.take()))
    elif given.command == "close":
        close(run, given)
    elif given.command == "status":
        status(run)
    elif given.command == "finish":
        sweep(run.path)
        run.log("запуск закончен")
        print(f"Копии и пробные файлы удалены. Журнал: {run.path}/log.md")


if __name__ == "__main__":
    main()
