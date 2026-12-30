#!/usr/bin/env python3
"""Helper of the recheck skill: snapshots, the closed copy for the reviewer, the Codex run, limits, the decision of the loop.

  recheck.py start [--loop | --eco] [--base REF] [--paths P...] [--files F...] [--open F...] [--hide GLOB...]     --open: a record of decisions or a plan that is checked itself; --eco: without Codex, everything by helpers on Sonnet
  recheck.py review RUN [--hide GLOB...] [--seen]     copy the project, run Codex on it, print the findings
  recheck.py prepare RUN NAME [--hide GLOB...] [--seen] [--urgent WHAT] [--bare WHY]     only the copy and the task text, for a reviewer or a judge that is not Codex; after the last look only for a leak, lost data, or a fix that was taken back because it had broken a scenario; --bare: the helper will work without a fence
  recheck.py reviewed RUN NAME --findings N           that reviewer has finished: count it as a review of this round. What the judge of the fixes says about the scenarios is read from his copy
  recheck.py snap RUN [FILE...]    remember the code before a fix; without git name the files that are about to change
  recheck.py undo RUN FILE...      put these files back as they were at the last snap; what lay there before stays in RUN/undone
  recheck.py try RUN COMMAND...    run a new test in the sandbox of Codex: it writes only into the project and into temporary folders
  recheck.py reject RUN --place P --what W --why Y    remember a dropped finding for three rounds; --place "сценарий N": the judge calls it broken, and there is a reason to leave it
  recheck.py cause RUN --place P --what W             remember a proven cause, to notice the same mistake next time
  recheck.py diff RUN [--steps]    all fixes since the start; --steps: apart, what each reviewer has seen first
  recheck.py close RUN --scenarios PASSED/TOTAL [--fixed FILE::FUNCTION ...]   end of a round: what next; --scenarios позже: in the one-off form the first fixes are looked at while the author still checks them
  recheck.py status RUN            where the run stands (read it again after the conversation was compacted)
  recheck.py limits [--wait]       what is left of the Codex limits; --wait sleeps until the five-hour window resets
  recheck.py finish RUN [--unseen WHY]       delete the copies and the trial files, keep the log; refuses while there is code that only its author has seen

The project itself is only read, except for "undo". Everything is kept in ~/.local/state/recheck, outside the project.
Exit codes: 0 fine, 1 mistake in the call, 3 the review did not happen, 4 the five-hour limit is used up, 5 the weekly one. "try" gives back the code of its command.
"""
import argparse
import bisect
import collections
import concurrent.futures
import contextlib
import csv
import datetime
import errno
import filecmp
import fnmatch
import functools
import glob
import hashlib
import itertools
import json
import os
import queue
import re
import shlex
import shutil
import signal
import socket
import stat
import string
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

WINDOWS, MAC = os.name == "nt", sys.platform == "darwin"
if WINDOWS:
    import _winapi
    import ctypes
    import msvcrt
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"        # otherwise Windows looks for git and Codex first of all in the current folder, and that is the project
else:
    import fcntl
os.environ["PATH"] = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p)) or os.path.dirname(sys.executable)          # a relative path means the folder where we stand, and somebody's code lies there. An empty PATH means it too

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL / "scripts"))
sys.dont_write_bytecode = True                    # the installed copy stays as git knows it
import box

STATE = Path(os.environ.get("RECHECK_STATE") or Path.home() / ".local/state/recheck")
CODEX = os.environ.get("RECHECK_CODEX", "codex")
MODEL, EFFORT = os.environ.get("RECHECK_MODEL", "gpt-6.3-astra"), os.environ.get("RECHECK_EFFORT", "high")
TITLE = "Профиль для ревью"                       # the section where a project tells about itself
HEADING = r"#+[ \t]+[*_]*(?:{})[ \t:*_#]*"

ROUNDS = 3               # the loop stops after this many rounds,
SAME_PLACE = 3           # at this fix of one and the same place,
GROWTH_FROM = 100        # or when the fixes are longer than the task; below this many lines they are not compared
SMALL = 100              # lines of code: up to here a change goes the short way, if nothing delicate is touched
ATTEMPTS = 2             # how many times a round may be sent back because a scenario fails, and the last look repeated because of a leak or lost data
REJECT_ROUNDS = 3        # for how many rounds a dropped finding is remembered
WEEK_LOW = 90            # per cent of the week used: time to warn
MINUTES = 90             # a review that takes longer is broken
BUILDER = "builder"      # who reads a text as somebody who acts by it; the name decides which task is given
WHOLE = ("opus", "claude")        # helpers that look at the whole change, beside Codex or in its place
JUDGES = {"judge": "triage", "plan": "plan", "fixes": "fixes"}        # who gets a task of its own: prompts/judge-*.md
ANSWERS = ".reviewer/scenarios.txt"        # in his copy the judge of the fixes leaves a line about every scenario
HELPER = "recheck-judge"          # the type of helper whose commands go only through box.py: agents/recheck-judge.md
MANY = 50 if MAC else 200          # so many places of the project are closed for him one by one. With each of them every command takes longer, on a Mac much longer, and with 800 the sandbox does not start
BARE = ("Песочницы здесь нет: домашняя папка, службы, базы и сеть настоящие. Прежде чем запускать тест или команду, прочитай, что они удаляют и меняют. "
        "То, что испортит настоящее, запускай только с подставными папками и всё равно назови: у разработчика они настоящие.")
FENCED = ("Команды идут только через песочницу. Каждую пиши так, между метками любой текст, в котором нет строки END:\n\n{}\n\nПисать можно в копию и во временную папку из `$TMPDIR`, остальной диск только читается. "
          + ("Закрыты общая `/tmp`, чужие сокеты вместе с Docker, launchd, буфер обмена и управление другими программами. В интернет пускает только прокси из окружения, прямое соединение не откроется. " if MAC else
             "Закрыты общая `/tmp`, systemd, D-Bus, Docker и экран, поэтому `DISPLAY` не задавай. ") +
          "Отказ вне копии — это ограда, а не ошибка проекта. Но у разработчика ограды нет: что там удаляется или меняется, назови. "
          f"Назови и то, что из-за неё не запустилось.\n\nСеть открыта, и базы, серверы и другие программы, которые отвечают по ней{' или через свой сокет' * (not MAC)}, настоящие. То, что в них удаляет или меняет, запускай только с подставными и всё равно назови.\n\n"
          "Записи решений проекта, его `AGENTS.md`, `CLAUDE.md` и история вне копии тоже закрыты: проверяй без них.\n\n"
          "Программы, оставленные в фоне, кончаются вместе со своей командой. " + ("Браузер за оградой не запускается." if MAC else "Браузеру нужен `--no-sandbox`."))
LAST = "ПОСЛЕДНИЙ ВЗГЛЯД"       # the rounds are over, but nobody has seen the last fixes yet
LATER, UNTOLD = "позже", "без чисел, полная проверка не закончена"        # in place of the numbers of the scenarios, and what the log says then: the next round needs them
SHOW = "Покажи их второму судье (stages/4-finish.md, «Последний взгляд»). То, что он найдёт, не чини, а назови в отчёте"
OVER = ("ГОТОВО", "СТОП", LAST)
BROKEN, UNKNOWN, PASSES = KINDS = ("нарушен", "не проверял", "проходит")         # what he may say about it, the worst first
LEAVE = "reject RUN --place \"сценарий НОМЕР\" --what ЧТО --why ПОЧЕМУ"
BACK = f"Повтори этот случай запуском и реши, снять исправление или оставить (stages/4-finish.md, «Последний взгляд», пункт 4). Оставляешь — запиши почему: {LEAVE}"
FORMS = {"loop": "Цикл", "eco": "Экономно", "once": "Один раз"}
COMPACTED = b'"subtype":"compact_boundary"'       # the mark that Claude Code leaves in the file of a conversation
COPY_LIMIT_MB = 2000     # more dependencies than this are not copied
BIG = 1_000_000          # bytes: a file outside git that is larger is a dump, not code
SEARCHED = 10_000        # so many folders below the fourth level are searched for closed files, a few seconds: more is a whole disk behind a link

# What Codex opens to the reviewer by itself. A program from any other place is opened alone or with its own folder: see "tools".
SYSTEM = ([os.environ[name] for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData") if name in os.environ] if WINDOWS
          else ["/System", "/Applications", "/bin", "/sbin", "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/libexec", "/usr/share"] if MAC
          else ["/bin", "/sbin", "/usr", "/etc", "/lib", "/lib64", "/nix/store", "/run/current-system/sw"])
# On a Mac programs are put into places of their own: the tools of Apple with git and python3, Python and Java from their own sites, Homebrew and MacPorts.
# Of the last two only the programs: "var" and the rest of "etc" are data and settings of local servers.
MAC_TOOLS = ["/Library/Developer", "/Library/Frameworks", "/Library/Java", "/Library/Java/JavaVirtualMachines/*", "/usr/local/go", "/nix/store", "/run/current-system/sw",
             *(f"{top}/{part}" for top in ("/opt/homebrew", "/usr/local", "/opt/local") for part in ("bin", "sbin", "lib", "libexec", "opt", "Cellar", "Caskroom", "Frameworks", "Library", "share", "include",
                                                                                                    "etc/ca-certificates", "etc/openssl@*/openssl.cnf", "etc/openssl@*/cert.pem", "etc/php", "etc/fonts"))]      # without these node, php and others do not even start
MAC_CLOSED = ["/private/tmp", "/private/var/tmp"]      # open by default, and full of files of other programs. The reviewer has a folder of its own for that
SETTINGS = ["etc/npmrc", "pip.conf", "pip.ini", ".condarc", "condarc", "condarc.d"]        # npm, pip and conda keep them in the folder of the program itself, and there may be a token of a private registry in them
INSTALLED = ("", "envs/*/", "versions/*/", "versions/*/envs/*/")       # so conda and pyenv keep further ones in theirs
COMMON = ([os.path.join(os.environ[name], "*") for name in ("ProgramData", "ProgramFiles", "ProgramFiles(x86)") if name in os.environ] if WINDOWS
          else ["/", "/usr", "/usr/local", "/etc", "/etc/xdg/pip", "/etc/conda"])          # and here they lie for all users of the computer. Codex opens most of it by itself

# Never reaches the reviewer, whether git tracks it or not: keys, passwords and anything that is already signed in somewhere.
SECRET = re.compile(r"""
      \.env(rc|[-_.].*)? | .*\.env | \.dev\.vars.* | \.?secrets?([-_.].*)?\.(json|ya?ml|toml|ini|txt|plist|xcconfig) | \.secrets?
    | .*credentials(.*\.(json|ya?ml|toml|ini|txt|csv|xml))? | .*passwords?\.(txt|csv|json) | \.?vault[-_]pass.*
    | auth\.json | token\.(json|pickle) | client_secret.*\.json | .*service.*account.*\.json | .*firebase-adminsdk.*\.json | .*[-_]key\.json | local\.settings\.json | wp-config\.php
    | .*\.(pem|key|p8|p12|pfx|jks|keystore|keytab|ppk|ovpn|kdbx|keychain(-db)?|mobileprovision) | id_(rsa|dsa|ecdsa|ed25519).*
    | [._]netrc | \.(npmrc|pypirc|pgpass|my\.cnf|htpasswd|git-credentials|s3cfg|boto) | rclone\.conf | kubeconfig.* | .*\.kubeconfig | .*\.tfvars(\.json)? | .*\.tfstate(\..*)?
    | .*\.har | .*storage.*state.*\.json | cookies.*\.(json|txt) | logins(-backup)?\.json | signedinuser\.json | local\ state
    | ((.*\ )?(cookies(\.binarycookies)?|(login|web)\ data(\ for\ account)?) | .*\.(session|db3?|sqlite3?))(-(wal|shm|journal))?
    """, re.X | re.I)
SECRET_PLACE = re.compile(r"(^|/)(\.(aws|ssh|gnupg|kube|azure|gcloud|secrets?|envs?|auth)/|\.docker/config\.json$"
                          r"|secrets?/(?!.*\.(py|[jt]sx?|mjs|go|java|kt|rb|php|rs|cs|swift|cpp|c|h|sh|sql|md)$))", re.I)
SECRET_OK = re.compile(r"\.env\.(example|sample)", re.I)
SPARE = re.compile(r"(\.(bak|backup|old|orig|save|swp|gz|bz2|xz|zst|zip|\d+)|~)+\Z", re.I)      # server.key.bak is closed as well as server.key
# How the author came to the solution: the reviewer judges the code, not the reasons.
GUIDES = ("AGENTS.md", "CLAUDE.md")                # the reviewer sees these without the sections where the reasons are
REASONS = ["docs/records", "docs/records.md", "docs/plan.md", "docs/decisions*", "docs/adr", "DECISIONS*.md", "PLAN*.md", ".claude/plans", "CLAUDE.local.md"]
# Outside git these kinds are somebody's pictures and papers. So is everything that is not a text, see "private".
PERSONAL = set("jpg jpeg png heic heif avif webp gif bmp tif tiff psd pdf epub mp3 ogg wav m4a mp4 mov avi mkv webm xls xlsx xlsm xlsb ods csv tsv doc docx odt rtf pages numbers ppt pptx odp"
               " eml mbox mht mhtml vcf ics zip gz tgz tar bz2 xz zst 7z rar dump bak log".split())
HEAVY = ["node_modules", ".venv", "venv"]         # dependencies; "vendor" too, when a package manager has made it
VENDOR = ["autoload.php", "composer", "modules.txt", "bundle"]
PACKAGES = re.compile(r"(?:.*/)?site-packages/(?P<python>[^/]+)|(?:.*/)?node_modules/(?P<npm>(?:@[^/]+/)?[^/]+)|(?:.*?/)??vendor/(?P<composer>[^/]+/[^/]+)", re.I)          # where a package begins, and its name
# What git ignores is private, but not this: it is built from code that can be seen, and without it a package does not start.
BUILT = re.compile(r"(^|/)(dist([-_.][^/]*)?|build|generated)/.*\.([cm]?js|css|py)$|(^|/)_*version_*\.\w+$|_pb2(_grpc)?\.pyi?$|\.(so|pyd|dll|dylib|mo|map|d\.ts)$", re.I)
OUTPUT, COMPILED = re.compile(r"(^|/)(dist([-_.][^/]*)?|build|generated)(/|$)", re.I), re.compile(r"(^|/)(lib|out|es|esm|cjs|umd|types)$", re.I)       # and all that lies in such a folder when git ignores it as a whole; the second kind only in packages of npm
TEXTS = re.compile(r"\.(md|markdown|rst|adoc)$")                # when nothing else has changed, the text is read by somebody who acts by it. Not "txt": requirements.txt is no text
PAPERS = re.compile(r"(^|/)(tests?|__tests__|spec|fixtures?|e2e)(/|$)|(\.|_|-)(test|spec)\.\w+$|(^|/)test_[^/]+$|\.(snap|svg)$|" + TEXTS.pattern)
NOT_CODE = re.compile(PAPERS.pattern + r"|\.(txt|lock|json|csv)$|(^|/)pnpm-lock\.yaml$")      # not counted as lines, but a change in package.json is a change
# Money, data, access: a change that touches these never takes the short way.
DELICATE = re.compile(r"migrat|drop\s+(table|column|index)|delete\s+from|truncate|unlink|rmtree|rm\s+-|passw|token|secret|auth(?!or(?!i[sz]))|permission|update\s+\S+\s+set\b|\bset\s+\S+\s*=|\.delete\(|os\.remove|payment|balance|price|amount|refund|invoice"
                      r"|деньг|сумм|оплат|баланс|парол|доступ", re.I)


def fail(text, code=1):
    print(text, file=sys.stderr)
    sys.exit(code)


def out(*command, cwd=None, env=None, check=True, data=None, fault="", nothing=0):
    """What a program prints, to the last byte: code goes this way too. "nothing" is the exit code by which a search says that it has found nothing."""
    done = subprocess.run(command, cwd=cwd, env={**os.environ, **(env or {})}, input=None if data is None else data.encode("utf-8", "surrogateescape"), capture_output=True)
    if check and done.returncode not in (0, nothing):
        fail(f"{fault or ' '.join(map(str, command[:6])) + '…'}: {done.stderr.decode('utf-8', 'replace').strip()[:600]}")
    return done.stdout.decode("utf-8", "surrogateescape")


def read(path):
    return json.loads(path.read_text(encoding="utf-8", errors="surrogateescape")) if path.exists() else []


def parse(text):
    try:
        return json.loads(text)
    except ValueError:
        return {}


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", errors="surrogateescape")


def deep(path):
    """Windows reaches a path of more than 260 letters only when it is written like this."""
    path = os.path.abspath(path)
    return path if not WINDOWS or path.startswith("\\\\?\\") else "\\\\?\\UNC" + path[1:] if path.startswith("\\\\") else "\\\\?\\" + path


def linked(one):
    """Is this path or entry of a folder a link, or a junction? This is how Windows links folders, and Python does not call it a link."""
    if one.is_symlink() or not WINDOWS:
        return one.is_symlink()
    return (one.stat(follow_symlinks=False) if isinstance(one, os.DirEntry) else os.lstat(one)).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT


def walk(top, into=lambda name: True):
    """Everything below this folder, with names as git writes them. A link is named but never followed: in the packages of pnpm links go round in circles."""
    rest = [""]
    while rest:
        base = rest.pop()
        try:
            with os.scandir(os.path.join(top, base.replace("/", os.sep))) as found:
                rows = list(found)
        except OSError:                                           # nobody can read it
            continue
        for entry in rows:
            yield base + entry.name, entry
            if entry.is_dir(follow_symlinks=False) and not linked(entry) and into(base + entry.name):
                rest.append(base + entry.name + "/")


def unlinked(path):
    """Was it a link? Then it is gone, and nothing has happened to what lies behind it."""
    link = os.path.lexists(path) and linked(path)
    if link:
        path.unlink()
    return link


def remove(path):
    """A reviewer may have left folders nobody can write to, and on Windows the files of git are read-only: they have to go as well."""
    if unlinked(path):
        return
    if WINDOWS:
        for _, entry in walk(deep(path)):
            if not linked(entry):
                os.chmod(entry.path, stat.S_IWRITE)
    else:
        subprocess.run(["chmod", "-R", "u+rwX", str(path)], capture_output=True)
    shutil.rmtree(deep(path), ignore_errors=True)


def inside(root, name, known=()):
    """A name relative to the project. From the current folder, if there is or was such a file, otherwise from the root: that is how we print names."""
    here = Path.cwd() if root in (Path.cwd(), *Path.cwd().parents) else root
    near, far = (relative(folder / name, root) for folder in (here, root))
    return far if there(root, far, known) and not there(root, near, known) else near


def relative(path, root):
    try:
        return Path(os.path.relpath(path, root)).as_posix()
    except ValueError:                                            # another disk of Windows
        return ".."


def there(root, name, known):
    return os.path.lexists(root / name) or any(within(k, [name]) for k in known)


def within(name, places):
    return any(p == "." or name == p or name.startswith(p + "/") for p in places)


def brief(names, most=12):
    """Names for a person: whole folders once there are too many files."""
    if len(names) > most:
        folders = collections.Counter(n.split("/", 1)[0] + "/" if "/" in n else n for n in names)
        names = [f"{n} ({count})" if n.endswith("/") else n for n, count in folders.items()]
    return ", ".join(names[:2 * most]) + (" …" if len(names) > 2 * most else "")


def listed(names, path):
    """Names for a person, and all of them in a file when they do not fit."""
    if len(names) <= 12:
        return brief(names)
    path.write_text("\n".join(names) + "\n", encoding="utf-8", errors="surrogateescape")
    return f"{brief(names)} (все имена: {path.as_posix()})"


# ---------------------------------------------------------------- keys inside the files

def listing(text):
    return "|".join(re.sub("#.*", "", text).split())


# How a key begins. No ordinary word begins like this:
SURE = listing(r"""
    sk-ant-[a-z]+[0-9]+- sk-or-v1- sk\.eyJ nvapi- tvly- pcsk_ tgp_v1_ lsv2_[a-z]{2}_                          # Anthropic, OpenRouter, Mapbox, Nvidia, Tavily, Pinecone, Together, LangSmith
    gh[oprsu]_ github_pat_ gl(pat|dt|rt|cbt|ptt|ft|soat|agent|oas|ffct|imt)- GR1348941 _gitlab_session= ATBB   # GitHub, GitLab, Bitbucket
    pypi-AgE dckr_[a-z]+_ CLOJARS_ AKCp cmVmdG                                                                 # PyPI, Docker, Clojars, Artifactory
    AIza AQ\.Ab GOCSPX- ya29\. ABSK bedrock-api-key-YmVk [A-Za-z0-9_~.]{3}[0-9]Q~ AQVN LTAI                    # Google, Amazon Bedrock, Azure, Yandex, Alibaba
    cf(ut|at|k|ast|oat)_ v1\.0-[0-9a-f]{24}- do[oprs]_v1_ HRKU- [a-z0-9]{14}\.atlasv1\. pscale_(tkn|pw|oauth)_ # Cloudflare, DigitalOcean, Heroku, Terraform, PlanetScale
    ops_eyJ AGE-SECRET-KEY-1 tskey- [ps]at\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9]{24}\. sha256~                       # 1Password, age, Tailscale, Harness, OpenShift
    xox[a-z]- xoxe[.-] hooks\.slack\.com/[a-z]+/ webhook\.office\.com/webhookb2/ discord(app)?\.com/api/webhooks/[0-9]+/ ([MNO][DTjz][AEIMQUYcgk][wxyz0-5]){5,6}[A-Za-z0-9]{0,3}\.[A-Za-z0-9_-]{6}\.       # Slack, Teams, Discord
    [rs]k_(live|test|prod)_ whsec_ shp(at|ca|pa|ss)_ sq0[a-z]{3}- EZ[AT]K FLWSECK(_TEST)?- duffel_(live|test)_ shippo_(live|test)_       # Stripe, Shopify, Square, EasyPost, Flutterwave, Duffel, Shippo
    AT[AC]TT3 lin_api_ figd_ PMAK- xkeysib- p8e- fio-u- rdme_ sm_[aps]at_ s-s4t2(ud|af)- (sc|ext|scauth|authress)_[a-z0-9]{5,30}\.[a-z0-9]{4,6}\.acc[_-]       # Atlassian, Linear, Figma, Postman, Brevo, Adobe, Frame.io, ReadMe, SettleMint, 42, Authress
    sntr(ys|yu)_ NRAK- dt0c01\.[A-Za-z0-9]{24}\. eyJrIjoi eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]*\. ZXlKaGJHY2lPaU             # Sentry, New Relic, Dynatrace, Grafana, any JWT
""")
# Names from the code may begin like this too, so the rest has to look drawn by lot: ".sk-folding-cube", "npm_config_cache", "dp.st.previousValue".
WORDY = listing(r"""
    sk-(proj|svcacct|admin|lf)- sk[-_] csk- fc- gsk_ r8_ xai- pplx- 1//0 y0_                                   # OpenAI, Langfuse and many others, Cerebras, Firecrawl, Groq, Replicate, xAI, Perplexity, Google, Yandex
    rubygems_ dapi pul- vc[a-z]_ nfp_ rnd_ sbp_ napi_ fo1_ fm1[ar]_ fm2_ hv[bs]\. dp\.(pt|st|ct|sa|scim|audit)\.          # RubyGems, Databricks, Pulumi, Vercel, Netlify, Render, Supabase, Neon, Fly, Vault, Doppler
    xapp- ntn_ pat[A-Za-z0-9]{14}\. glc_ re_ sgp_ base64:                                                     # Slack, Notion, Airtable, Grafana, Resend, Sourcegraph, Laravel
""")
# And these are told by the length: a Telegram bot, AWS, Hugging Face, Facebook and Square, Facebook apps, Twilio, Supabase, 1Password, ClickHouse, Infracost, Octopus, MaxMind, Scalingo, old Notion, NuGet, crates.io, npm and Prefect, GitLab, Grafana, Google, Resend, SendGrid.
EXACT = {"(bot)?[0-9]{6,12}:A": "[A-Za-z0-9_-]{34}", "A(KIA|SIA|BIA|CCA|3T[A-Z0-9])": "[A-Z0-9]{16}", "(hf|api_org)_": "[A-Za-z0-9]{34}", "EAA[A-Z]": "[A-Za-z0-9_-]{60,}", r"[0-9]{15,16}(\||%7C)": "[A-Za-z0-9_-]{27,40}", "SK": "[0-9a-fA-F]{32}",
         "sb_secret_": "[A-Za-z0-9_-]{31}", "A3-[A-Z0-9]{6}-": "[A-Z0-9-]{26,30}", "4b1d": "[A-Za-z0-9]{38}", "ico-": "[A-Za-z0-9]{32}", "API-": "[A-Z0-9]{26}", "[A-Za-z0-9]{6}_": "[A-Za-z0-9]{29}_mmk", "tk-us-": "[A-Za-z0-9_-]{48}",
         "secret_": "[A-Za-z0-9]{43}", "oy2": "[a-z0-9]{43}", "cio": "[A-Za-z0-9]{32}", "(npm|pnu)_": "[A-Za-z0-9]{36}", "gl(pat|dt|rt|cbt|ft|soat|ffct)-": "[A-Za-z0-9_-]{20}", "glsa_": "[A-Za-z0-9]{32}_[0-9A-Fa-f]{8}", "GOCSPX-": "[A-Za-z0-9_-]{28}",
         "re_[A-Za-z0-9]{8}_": "[A-Za-z0-9]{24}", r"SG\.": r"[A-Za-z0-9_-]{20,24}\.[A-Za-z0-9_-]{39,50}"}
BODY, SIGN = "[A-Za-z0-9_./+=~-]{16,}", "[A-Za-z0-9!@#$%^&*()_=+-]"
MIXED = SIGN + "{40,}"                            # this is how Django makes its keys
BORDER = r"""\\[nrt]|\\x[0-9A-Fa-f]{2}|\\u[0-9A-Fa-f]{4}|%[0-9A-Fa-f]{2}|[ "'`]-[A-Za-z]"""      # a letter before a key that is not a part of it: "\nghp_…", "%3Dghp_…", "-pghp_…"
# A key without such a beginning is told by what it is called; the last names are the way into a Telegram account. Between the name and the value stand a few signs, or also a type, or the place to look first:
# api_key = "…", "clientSecret": "…", setenv("TOKEN", "…"), --token …, apiKey: string = "…", ApiKey { get; set; } = "…", <add key="Token" value="…"/>, key = process.env.KEY || "…"
NAMES = ("key", "token", "secret", "pass", "pwd", "cred", "api_?hash", "string_?session", "session_?string")
NAME = "|".join("".join(f"[{c.upper()}{c}]" if c.isalpha() else c for c in word) for word in NAMES)
FIELD = f"(?:{NAME})(?![Ii][SsZz])(?:[A-Za-z0-9_]|-(?=[A-Za-z0-9])){{0,40}}" + r"""(?:["'`]?(?:[][ .&<>*|?!=():\t][][A-Za-z0-9_ .&<>*|?!=():\t]{0,60})?(?:=>?|<-|[|][|]|[?][?:]| or|:|[(]) *["'`]|["'`][)]?, *["'`\\]{1,3}| *[{] *get;[^=]{1,30}= *["'`]|[]["'`=:>(){}|?*\\ \t]{1,60})"""
AUTH = r"""(?:[Bb](?:earer|asic)|[Aa]uthorization["': ]+[A-Za-z-]+) """
# These patterns are slow, so they do not get the whole text. Beginnings of keys are looked for among its long words, each of them once; names and addresses only in lines with one of these marks.
# git grep would find them as well, but on a Mac it takes minutes for that
WORD = re.compile(rb"[A-Za-z0-9_./+=~:|%-]{16,}")         # all signs that stand in a key with such a beginning
MARKS = {*(max(name.split("_?"), key=len).encode() for name in NAMES), b"bearer", b"basic", b"authorization", b"://"}
PEM = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----(?P<body>(?:(?!-----BEGIN ).)*?)(?=-----END )", re.S)
# The last line of a private key may be too short to be looked for: it is covered where it stands, after a covered one. A quote or the end of a line stands on both sides of it, but not of a name in the code
TAIL = re.compile(r"""(\A[\d+/=]{0,80}\s[\s#*>+|/-]{0,80}|["'`]|\\[nrt\n][ \t]*|&#\w+;)((?:\\u00[0-9A-Fa-f]{2}|\\/|[A-Za-z0-9+/=]){1,60})(?=["'`]|\\+[nrt]|&#|\s*(?:\n|\Z))""")
LEFT = "(?:(?<![A-Za-z0-9])|" + "|".join(f"(?<={one})" for one in BORDER.split("|")) + ")"
KEY = re.compile(f"{LEFT}(?:{SURE}|(?P<wordy>{WORDY}))(?P<body>{BODY})")
COUNTED = re.compile(f"{LEFT}(?:{'|'.join(f'{a}(?P<n{n}>{b})' for n, (a, b) in enumerate(EXACT.items()))})(?![A-Za-z0-9])")
CALLED = re.compile(rf"""(?:(?P<name>{FIELD})|{AUTH})(?:(?P<body>(?:django{SIGN}{{50,}}|{BODY}(?![)&#](?![\w.-]+[=;]){SIGN}{{0,50}}[!@$^*(])|{MIXED}|{BODY})(?=(?P<end>["'`\s;,)}}\]&<|\\#]|$)))|{BODY}|{MIXED})""")      # the last two only pass by what is no value: otherwise "key=key=key=…?" takes hours
ADDRESS = re.compile(r"""://(?P<who>[^][ "'`<>/:@?#\s]*):(?!\d{1,5}[?#]\w+=)(?P<body>[^][ "'`<>/@\s]{6,})@(?!sha256:)""")
NO_PASSWORD = re.compile(r"[$%#\\]*[{(].*[)}]\w?|&lt;.*&gt;|[$]+(env:)?\w+|%+\w+%+|(%[a-z])+|[x*.]+|__.*__|(?-i:_*[A-Z]+\d{0,2}(_+([A-Z]+\d{0,2}|\d{1,2}))+_*)|[-_.!]*((my|your|the|some|test|db|user|app|super|top|root|admin|postgres|mysql|secret|pass|password|passwd|pwd|pw|пароль|example|change|me|here)[-_.!]*)+\d{0,3}", re.I)       # a variable, stars or words that stand for a password
SAMPLE = re.compile("example|placeholder|dummy|change.?me|redacted|1234567|abcdefg|00000|chacha20|^sha[0-9]+-", re.I)
NO_SECRET = re.compile("public|publishable|pubkey|finger|fpr|recv|gpg_?keys?[^a-z]|sha[0-9]|digest|checksum", re.I)
KIND = str.maketrans(dict.fromkeys(string.ascii_lowercase, "a") | dict.fromkeys(string.ascii_uppercase, "A") | dict.fromkeys(string.digits, "0"))


def drawn(run):
    """Is it drawn by lot, and not a name from the code? Then small letters, capitals and digits take turns all the time. In "ed25519PrivateKeyBytes" they do not."""
    kinds = run.translate(KIND)
    digits, capitals, turns = kinds.count("0"), kinds.count("A"), sum(a != b for a, b in zip(kinds, kinds[1:]))
    mixed = capitals and "a" in kinds
    return turns > (0.38 if mixed else 0.15) * len(run) and (2 < digits < len(run) - 2 or mixed and digits and capitals > 0.3 * len(run))


def keys_in(m):
    """What has to be covered in this match."""
    body = m[m.lastgroup] if m.re is COUNTED else m["body"]
    if not body:
        return []
    if m.re is PEM:                                               # its lines, all of one length, but not what stands around them: quotes, b"", k.append(…). If there is more of that, it is no key, but a test about its marks
        parts = [(part, len(re.sub(r"\\u.{4}|\\/", "+", part))) for part in re.split(r"\\[nrt]|(?!\\/|\\u[0-9A-Fa-f]{4})[^A-Za-z0-9+/=]", body) if re.search("[A-Za-z0-9]", part)]
        full = max((size for _, size in parts), default=0)
        lines = [(part, size) for part, size in parts if size > 39 or size > 15 and (size == full or drawn(part))]
        sure = len(set("".join(part for part, _ in lines))) > 23 and sum(size for _, size in lines) > max(39, sum(size for _, size in parts) / 2)
        return [part for part, _ in lines] if sure else []
    if m.re is ADDRESS:
        if NO_PASSWORD.fullmatch(body) or body == m["who"]:
            return []
        return [f":{body}@" if len(body) < 8 or re.fullmatch(r"[A-Za-z_-]+|\d+", body) else body]       # an ordinary word or number is covered only here: elsewhere it is a part of the code
    if SAMPLE.search(body):
        return []
    if m.re is COUNTED:
        return [body] if len(set(body)) > 7 and re.search("[A-Z0-9]", body) else []
    if m.re is KEY and not m["wordy"]:                            # not "ghp_import-2.1.0-py3-none-any.whl"
        sure = len(set(body)) > 7 and any(re.search("[A-Z0-9]", run) for run in re.findall("[A-Za-z0-9]{8,}", body))
        return [body.rstrip("=./~+-_")] if sure else []
    if m.re is CALLED and m["name"]:
        before = m.string[max(0, m.start() - 40):m.start()]
        name = re.search(r"(?:\\[nrt])?([\w-]*)\Z", before)[1] + m["name"]                  # the whole name: PUBLIC_KEY, keyFingerprint
        spaced = re.fullmatch(r"[\w-]+\s+`?", name)                                # "ENV API_KEY …"
        index = re.match(r"(?i:keys?)\s", name) and (re.search(r"((?i:unique|primary|foreign|fulltext|spatial)|ADD|DROP|RENAME)\s+$", before) or re.search(r"(^|[\n,(]|\\n)\s*$", before) and re.match(r"[`\"]?\s*\(", m.string[m.end():m.end() + 9]))      # "DROP FOREIGN KEY FK_8D93D649F5B7AF75", "KEY `name` (`column`)"
        version = re.match(r"v?\d+\.\d+\.\d+-([\w.]+[.-])?\d{8,14}-[0-9a-f]{7,12}(?![0-9A-Za-z])", body)            # "go-keychain v0.0.0-20190712205309-48d3d31d256d"
        if NO_SECRET.search(name) or index or version or not (spaced or name.startswith("--") or re.search(r"""[=:>(|?,]|\s["']$""", m["name"])):
            return []
        called = name.rstrip()[-1] == "(" and not re.search("[!@$^*(]", body) or re.match(r"[A-Za-z_]+\.", body) and (body[:5] in ("this.", "self.") or not any(map(drawn, re.findall("[A-Za-z0-9]{20,}", body))))          # "getToken(…", "self.key…"
        typed = name[-1] in " \t{" and re.fullmatch(r"[A-Za-z_]\w*", body) and (re.match("[A-Z][a-z]", name) and body[0].islower() and len(body) < 28 if spaced else m["end"] in tuple(";,)}]") and len(re.findall(r"\d", body)) < 4)      # "SecretKey aes256GcmKeyV2x;", "{token: getToken2x4}"
        if name[-1] not in "\"'`" and (called or typed) or re.match("0[xX](.{1,31}|.{40})$", body):                          # without quotes it may be a name from the code; and a number of less than 128 bits or an address in Ethereum is no key
            return []
    whole = re.fullmatch("(?=.*[a-z])(?=.*[A-Z])[A-Za-z0-9]{28,}", re.sub("[+/_-]|=+$", "", body))              # base64 is one string: "+", "/", "-" and "_" do not cut it
    sure = any(map(drawn, re.findall("[A-Za-z0-9]{12,}|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}", body))) or whole and (drawn(whole[0]) or m.re is KEY and len(set(whole[0])) > 23) or re.search("[!@$^*(]", body) and drawn(body)
    return [re.sub("^0[xX]", "", body).strip("=./~+-_")] if sure else []


def zeros(key, number):
    """The same shape without the secret: a zero for every sign but those that hold the shape, and at the end the number, which tells one key from another."""
    spot = r"%[0-9A-Fa-f]{2}|\\u[0-9A-Fa-f]{4}|(?<!\\)[^-_./+=~:@\\]"
    rest = iter(str(number).zfill(len(re.findall(spot, key))))
    return re.sub(spot, lambda m: next(rest), key)


def ending(m):
    """A private key whose long lines are covered, now with the short one at its end."""
    head, zero, end = m[0].rpartition("0" * 8)
    return head + zero + TAIL.sub(lambda t: t[1] + zeros(t[2], 0), end) if zero else m[0]


def marked(text):
    """The lines of this text where a key may have its name, or a password its address."""
    low, found = text.lower(), set()
    for mark in MARKS:
        at = low.find(mark)
        while at >= 0:
            end = low.find(b"\n", at)
            end = len(low) if end < 0 else end
            found.add((low.rfind(b"\n", 0, at) + 1, end))
            at = low.find(mark, end)
    return [text[begin:end] for begin, end in sorted(found)]


class Keys:
    """Keys and passwords that stand right in the code. The file stays in sight, only the key is covered, and in every other place where it stands as well."""

    def __init__(self):
        self.found = {}                                           # key: its turn and its number

    def learn(self, text, *patterns):
        for pattern in patterns or (PEM, KEY, COUNTED, CALLED, ADDRESS):
            for key in (key for m in pattern.finditer(text) for key in keys_in(m)):
                self.found.setdefault(key, (pattern in (CALLED, ADDRESS), -len(key), len(self.found) + 1))

    def finder(self):
        """A question to a text: does one of the keys stand in it? There may be thousands, as lines of test certificates. Then the long ones are looked for only in long words, and by their first signs."""
        known, begins = [key.encode("utf-8", "surrogateescape") for key in self.found], {}
        if len(known) > 100:
            for key in filter(WORD.fullmatch, known):
                begins.setdefault(key[:16], []).append(key)
            known = [key for key in known if not WORD.fullmatch(key)]

        def held(word):
            return any(word.startswith(key, n) for n in range(len(word) - 15) for key in begins.get(word[n:n + 16], ()))
        return lambda text: any(key in text for key in known) or bool(begins) and any(map(held, set(WORD.findall(text))))

    def cover(self, text):
        for key in sorted(self.found, key=self.found.get):        # first those with a beginning that tells whose key it is, that stays; then the longest: one password may be the beginning of another
            text = text.replace(key, zeros(key, self.found[key][2]))
        return PEM.sub(ending, text)


# ---------------------------------------------------------------- snapshots of the code

GONE = f"0 {'0' * 40}\t"                          # with a name after it: this file is not there


class Shadow:
    """Keeps every state of the code in a git repository of its own. The .git of the project is only read."""

    def __init__(self, run):
        self.run, self.root, self.git, self.keys = run, Path(run.data["root"]), run.path / "shadow.git", Keys()
        self.listed, self.learned, self.holding = {}, set(), {}   # files of every state; contents whose keys are known already; and in which of them stands one of so many keys

    def call(self, *arguments, tree=None, index=None, data=None, fault="", nothing=0):
        env = {"GIT_DIR": str(self.git), "GIT_WORK_TREE": str(tree or self.root), "LC_ALL": "C", **({"GIT_INDEX_FILE": str(index)} if index else {})}
        return out("git", *arguments, cwd=tree or self.root, env=env, data=data, fault=fault, nothing=nothing).strip("\n")

    def create(self):
        out("git", "init", "-q", "--bare", str(self.git))
        out("git", "--git-dir", str(self.git), "config", "core.bare", "false")
        (self.git / "info").mkdir(exist_ok=True)
        ignore = [*HEAVY, "__pycache__", ".cache"]
        if self.run.data["git"]:                                  # borrow the objects of the project, copy nothing
            objects, own = (Path(out("git", "rev-parse", "--path-format=absolute", "--git-path", name, cwd=self.root).strip()) for name in ("objects", "info/exclude"))
            (self.git / "objects/info").mkdir(exist_ok=True)
            (self.git / "objects/info/alternates").write_bytes(objects.as_posix().encode("utf-8", "surrogateescape") + b"\n")
            ignore += own.read_text(encoding="utf-8", errors="surrogateescape").splitlines() if own.exists() else []
            for row in out("git", "config", "--get-regexp", r"^core\.(autocrlf|eol|filemode|ignorecase|precomposeunicode|symlinks)$", cwd=self.root, nothing=1).splitlines():
                name, _, value = row.partition(" ")               # the project says how its files look on the disk; "ignorecase" alone means "true"
                out("git", "--git-dir", str(self.git), "config", name, value if " " in row else "true")
        out("git", "--git-dir", str(self.git), "config", "core.longpaths", "true")
        (self.git / "info/exclude").write_bytes(("\n".join(ignore) + "\n").encode("utf-8", "surrogateescape"))

    def take(self):
        """The code as it is now: what git tracks at this moment, and of everything else only what is not private."""
        fault, lines = "Снимок кода не получился", lambda rows: "".join(row + "\0" for row in rows)
        rows = {row.split("\t", 1)[1]: row for row in out("git", "ls-files", "-s", "-v", "-z", cwd=self.root).split("\0") if row} if self.run.data["git"] else {}      # "H 100644 <id> 0\tname"
        had = {row[2:]: row[0] for row in self.call("ls-files", "-v", "-z").split("\0") if row}
        self.call("update-index", "-z", "--index-info", data=lines([GONE + n for n in had if n not in rows] + [row[2:] for n, row in rows.items() if row[0] != "H" or had.get(n) != "H"]), fault=fault)
        self.still = [n for n, row in rows.items() if row[0] in "hsS"]        # git was told not to look at local changes in these: they stay as they are in git
        self.call("update-index", "--skip-worktree", "-z", "--stdin", data=lines(self.still), fault=fault)
        self.call("add", "-u", fault=fault)
        others = [n for n in self.call("ls-files", "--others", "--exclude-standard", "-z", "--", *self.run.data["scope"]).split("\0") if n]
        self.nested = [n.strip("/") for n in others if n.endswith("/")]
        self.others = [n for n in others if not n.endswith("/") and not vendored(self.root, n)]
        self.loose = [n for n in self.others if not secret(n) and not private(self.root / n)]
        self.call("update-index", "--add", "--remove", "-z", "--stdin", data=lines(self.loose), fault=fault)
        return self.call("write-tree")

    def filters(self, names):
        """What stands between git and the disk for these files. Only the project's own git knows all its rules."""
        ask, data = ("check-attr", "-z", "--stdin", "filter"), "".join(n + "\0" for n in names)
        rules = (out("git", *ask, cwd=self.root, data=data) if self.run.data["git"] else self.call(*ask, data=data)).split("\0")
        return {n: rule for n, rule in zip(rules[::3], rules[2::3]) if rule not in ("unspecified", "unset")}

    def exact(self, tree):
        """The same state as it lies on the disk, for "undo": git keeps a text with other line ends, and a filter may take a password or the results of a notebook out of it. What differs goes into one file for each state, because thousands of small ones take a minute on Windows.
        Only the large files of Git LFS and the like are left to it: they lie in a storage of their own."""
        rows, rights = self.rows(tree), []
        names = [n for n in rows if rows[n][0].startswith("100") and n not in self.still]
        large = {n for n, rule in self.filters(names).items() if re.search("lfs|annex", rule)}
        with zipfile.ZipFile(self.git / "exact.new", "w") as kept:
            for name in names:
                (mode, _, blob), key = rows[name], name.encode("utf-8", "surrogateescape").hex()
                if name in large:
                    kept.writestr(key + ".large", b"")
                    continue
                with contextlib.suppress(FileNotFoundError):
                    text = Path(deep(self.root / name)).read_bytes()
                    if hashlib.new("sha1" if len(blob) == 40 else "sha256", b"blob %d\0" % len(text) + text).hexdigest() != blob:
                        kept.writestr(key, text)
                    right = mode if WINDOWS else "100755" if os.access(self.root / name, os.X_OK) else "100644"
                    rights += [f"{right} {blob}\t{name}"] * (right != mode)
        laid = self.edit(tree, rights)
        os.replace(self.git / "exact.new", self.git / f"exact-{laid}.zip")
        return laid

    def unlike(self, shown, tree):
        """Of the shown files those that are shown otherwise than they lie on the disk: a filter takes a password out of them, git was told not to notice local changes, or it is a link to what is not shown."""
        rows, asked, found, base = self.rows(tree), collections.defaultdict(list), set(), os.path.realpath(self.root)
        for name in {*self.still, *self.filters(list(rows))}:
            if name in rows and rows[name][0].startswith("100") and (self.root / name).is_file():
                asked[rows[name][2]].append(name)
        for blob, text in self.texts(sorted(asked)):
            for name in asked[blob]:
                path = Path(deep(self.root / name))
                if not len(text) <= 2 * path.stat().st_size <= 4 * len(text) or path.read_bytes().replace(b"\r\n", b"\n") != text.replace(b"\r\n", b"\n"):           # a large file is not even read
                    found.add(name)
        return found | {n for n in shown if n in rows and rows[n][0] == "120000" and relative(os.path.realpath(self.root / n), base) not in shown - found}

    def lay(self, name, tree):
        """Returns this file as it lay on the disk in the state that "exact" has kept."""
        kept = self.git / f"exact-{tree}.zip"
        (mode, _, blob), key, path = self.rows(tree)[name], name.encode("utf-8", "surrogateescape").hex(), Path(deep(self.root / name))
        if mode.startswith("100") and tree == self.run.data["exact"]:
            with zipfile.ZipFile(kept if kept.exists() else self.git / "exact.zip") as kept:          # a former version kept the last state only
                if key + ".large" not in kept.namelist():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(kept.read(key) if key in kept.namelist() else self.text(blob).encode("utf-8", "surrogateescape"))
                    if mode == "100755":
                        path.chmod(path.stat().st_mode | (path.stat().st_mode & 0o444) >> 2)
                    return
        self.call("restore", "--source", tree, "--worktree", "--", ":(literal)" + name)

    def visible(self, names):
        """Of these files the ones a reviewer may see. What is encrypted in git lies open on the disk: once closed, it is closed to the end of the run."""
        coded = {*self.run.data["coded"], *(n for n, rule in self.filters(names).items() if re.search("crypt|sops|secret|vault|openssl|gpg", rule))}
        self.run.data["coded"] = sorted(coded)
        return [n for n in names if n not in coded and not hidden(n, self.run.data["hide"], self.run.data["open"])]

    def files(self, tree):
        return list(self.rows(tree))

    def dark(self, shown, *trees):
        """Files of the project that the reviewer does not get: first those that we close, then those that git ignores. Of whole ignored folders nothing is said."""
        ignored = self.call("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z").split("\0") if self.run.data["git"] else []
        return {*(n for tree in trees for n in self.files(tree)), *self.others, *self.run.data["coded"]} - shown, {n for n in ignored if n and n[-1] != "/" and not vendored(self.root, n)} - shown

    def diff(self, *arguments):
        return self.call("diff", "--no-ext-diff", "--no-color", "--no-renames", *arguments)

    def names(self, before, after):
        return [n for n in self.diff("--name-only", "-z", before, after).split("\0") if n]

    def lines(self, before, after, both=False):
        """Added lines of real code, with "both" deleted ones too, whichever is more. Tests, documents and data do not count."""
        rows = [row.split("\t", 2) for row in self.diff("--numstat", "-z", before, after).split("\0") if row]
        added, deleted = (sum(int(row[n]) for row in rows if row[n] != "-" and not NOT_CODE.search(row[2])) for n in (0, 1))
        return max(added, deleted) if both else added

    def mix(self, tree, source, names):
        """The state "tree" where these files look as they do in "source"; without a source, as if they had never been there."""
        rows = {row.split("\t", 1)[1]: row for row in self.call("ls-tree", "-r", "-z", source).split("\0") if row} if source else {}
        return self.edit(tree, [rows.get(n, GONE + n) for n in names])

    def edit(self, tree, rows):
        index = self.git / "mix.index"
        self.call("read-tree", tree, index=index)
        self.call("update-index", "-z", "--index-info", index=index, data="".join(row + "\0" for row in rows))
        return self.call("write-tree", index=index)

    def rows(self, tree):
        """Every file of this state: its mode, type and id. A state never changes, so git is asked once."""
        if tree not in self.listed:
            self.listed[tree] = {row.split("\t", 1)[1]: row.split("\t", 1)[0].split() for row in self.call("ls-tree", "-r", "-z", tree).split("\0") if row}
        return self.listed[tree]

    def blobs(self, tree):
        return {blob for _, kind, blob in self.rows(tree).values() if kind == "blob"}

    def text(self, blob):
        return out("git", "--git-dir", str(self.git), "cat-file", "blob", blob)

    def texts(self, blobs):
        """These contents one after another: all at once they may not fit into the memory."""
        if not blobs:
            return
        with tempfile.TemporaryFile() as asked:
            asked.write("".join(blob + "\n" for blob in blobs).encode())
            asked.seek(0)
            process = subprocess.Popen(["git", "--git-dir", str(self.git), "cat-file", "--batch"], stdin=asked, stdout=subprocess.PIPE)
            for blob in blobs:
                head = process.stdout.readline().split()          # "<id> blob <size>", or "<id> missing", or nothing when git is gone
                text = process.stdout.read(int(head[2]) + 1) if len(head) == 3 else b""
                if not text.endswith(b"\n") or len(text) != int(head[2]) + 1:
                    fail(f"Поиск ключей в коде не получился: git не отдал содержимое {blob}")
                yield blob, text[:-1]
            process.communicate()

    def study(self, *trees):
        """Learns the keys of the request, of these states and of all that this run has seen before: a key that had its name in the first round may stand without it in the third."""
        data, request = self.run.data, self.run.path / "request.md"
        self.keys.learn(data["where"] + "\n" + (request.read_text(encoding="utf-8") if request.exists() else ""))
        data["studied"] = [t for t in dict.fromkeys([*data["studied"], data.get("before"), data.get("first"), *trees]) if t]
        for tree in data["studied"]:
            fresh, words, lines = self.blobs(tree) - self.learned, {}, []
            for _, text in self.texts(sorted(fresh)):
                words.update((text[max(0, m.start() - 1):m.end()], 0) for m in WORD.finditer(text))         # with the sign before it: a key does not begin in the middle of a word
                lines += marked(text)
                if b"PRIVATE KEY" in text:
                    self.keys.learn(text.decode("utf-8", "surrogateescape"), PEM)
            self.keys.learn(b"\n".join(filter(re.compile(b"[A-Z0-9]").search, words)).decode("latin-1"), KEY, COUNTED)       # no key consists of small letters only, but most long words do
            self.keys.learn(b"\n".join(lines).decode("utf-8", "surrogateescape"), CALLED, ADDRESS)
            self.learned |= fresh

    def keyed(self, *trees):
        """Files of these states, open to a reviewer, that have keys inside."""
        self.study(*trees)
        count, held, names = len(self.keys.found), self.keys.finder(), set()
        for tree in trees if count else ():
            for blob, text in self.texts(sorted(b for b in self.blobs(tree) if self.holding.get(b, (0, 0))[0] != count)):
                self.holding[blob] = count, held(text)
            names |= {n for n, (_, _, blob) in self.rows(tree).items() if self.holding.get(blob, (0, 0))[1]}
        return set(self.visible(sorted(names)))

    def open(self, *trees):
        """The same states the way a reviewer may see them: without closed files, without the author's reasons in the instructions, with zeros in place of keys."""
        self.study(*trees)
        opened = []
        for tree in trees:
            rows, keyed = self.rows(tree), self.keyed(tree)
            seen = set(self.visible(list(rows)))
            changed = [GONE + n for n in rows if n not in seen]
            for name in seen:
                mode, _, blob = rows[name]
                told = name.rsplit("/", 1)[-1] in GUIDES
                if (told or name in keyed) and mode != "120000":
                    was = self.text(blob)
                    safe = self.keys.cover(without_reasons(was) if told else was)
                    changed += [f"{mode} {self.call('hash-object', '-w', '--stdin', data=safe)}\t{name}"] if safe != was else []
            opened.append(self.edit(tree, changed))
        return opened

    def export(self, tree, target):
        index = self.git / "export.index"
        self.call("read-tree", tree, index=index)
        self.call("checkout-index", "-a", "-f", tree=target, index=index)


def without_reasons(text):
    """Instructions of a project without the sections where it tells its profile and keeps its decisions."""
    kept, inside, fence = [], 0, False
    for line in text.splitlines(keepends=True):
        fence ^= line.lstrip().startswith("```")
        level = len(line) - len(line.lstrip("#")) if not fence and re.match(r"#+[ \t]", line) else 0
        if level and (not inside or level <= inside):
            inside = level if re.fullmatch(HEADING.format(TITLE + "|Записи"), line.strip(), re.I) else 0
        if not inside:
            kept.append(line)
    return "".join(kept)


def private(path):
    """A file outside git that is not code: somebody's picture, paper, table or dump."""
    if path.is_symlink() or path.suffix.lower().lstrip(".") in PERSONAL:
        return True
    try:
        with path.open("rb") as file:
            return path.stat().st_size > BIG or b"\0" in file.read(8000)
    except OSError:                                               # nobody can read it, the reviewer cannot either
        return True


def made(folder):
    """Has a package manager made this folder? "vendor" may just as well be the project's own code."""
    return folder.name in HEAVY or folder.name == "vendor" and any((folder / n).exists() for n in VENDOR)


def vendored(root, name):
    parts = name.split("/")
    return any(part == "vendor" and made(root.joinpath(*parts[:n + 1])) for n, part in enumerate(parts[:-1]))


def secret(name):
    bare = SPARE.sub("", name)
    return not SECRET_OK.fullmatch(name.rsplit("/", 1)[-1]) and bool(SECRET.fullmatch(bare.rsplit("/", 1)[-1]) or SECRET_PLACE.search(name) or SECRET_PLACE.search(bare))


def hidden(name, extra=(), named=()):
    return secret(name) or name not in named and any(covers(p, name, exact=True) for p in REASONS) or any(covers(p, name) for p in extra)


def covers(pattern, name, exact=False):
    """"*.sql" closes DUMP.SQL as well, but our own PLAN*.md is not a page about a plan: with "exact" the case of letters counts."""
    same = str if exact else str.lower
    return bool(rule(same(pattern)).match(same(f"/{name}")))


@functools.lru_cache(maxsize=None)
def rule(pattern):
    """"samples" and "samples/*" mean everything below, at any depth; each "**/" may also mean no folder at all."""
    first, *rest = re.split(r"(?<![^/])\*\*/", pattern)
    ways = [first]
    for part in rest:
        ways = [way + gap + part for way in ways for gap in ("", "*/")]
    return re.compile("|".join(fnmatch.translate(f"*/{way}{end}") for way in ways for end in ("", "/*")))


def plain(pattern):
    pattern = pattern.replace("\\", "/") if WINDOWS else pattern
    return re.sub(r"/\*\*$", "", pattern.strip(" `").removeprefix("./")).strip("/")


# ---------------------------------------------------------------- a run and its memory

def empty():
    """What a run begins with. One that a former version has begun may lack some of it, and an update must not break it: it acts at once in all sessions."""
    return {"paths": [], "reviews": [], "rounds": [], "attempts": 0, "tried": {"fixed": [], "tree": ""}, "prepared": {}, "bare": [], "coded": [], "shown": "", "asked": "", "keyed": [], "named": [], "studied": [], "exact": "", "open": [], "others": [], "text": False, "talk": {}, "left": {}}


@contextlib.contextmanager
def alone(lock):
    if not WINDOWS:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield
        return
    while True:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            break
        except OSError as error:
            if error.errno != errno.EDEADLK:                      # this one only means that ten seconds were not enough
                raise
    try:
        yield
    finally:
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


class Run:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        if not (self.path / "run.json").exists():
            fail(f"Нет такого запуска: {path}. Начни с «recheck.py start».")
        self.data, self.name = {**empty(), **read(self.path / "run.json")}, self.path.as_posix()         # a shell of Windows eats "\\"
        self.shadow = Shadow(self)

    @contextlib.contextmanager
    def change(self):
        """One writer at a time: in the first round of a critical project two reviewers work side by side."""
        with (self.project / "lock").open("w") as lock, alone(lock):
            self.data = {**empty(), **read(self.path / "run.json")}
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
        found = re.search(rf"^{HEADING.format(TITLE)}\n(.*?)(?=^#|\Z)", text, re.S | re.M | re.I)
        if found:
            return found[1].strip()
    return ""


def about(text, name):
    found = re.search(rf"{name}[^:\n]*:(?:\*\*)?[ \t]*(.+)", text, re.I)
    return found[1].strip() if found else ""


def boundary(root, given):
    """The commit before the task: where this branch left the main one."""
    if given:
        given = out("git", "rev-parse", "--verify", given + "^{commit}", cwd=root).strip()
        return out("git", "merge-base", "HEAD", given, cwd=root, check=False).strip() or given
    for main in ("origin/HEAD", "origin/main", "origin/master", "main", "master", "HEAD"):
        if out("git", "rev-parse", "-q", "--verify", main, cwd=root, check=False).strip():
            return (out("git", "merge-base", "HEAD", main, cwd=root, check=False) or out("git", "rev-parse", "HEAD", cwd=root)).strip()


def start(given):
    here = Path.cwd()
    top = out("git", "rev-parse", "--show-toplevel", cwd=here, check=False).strip()
    root = Path(top) if top else here
    home = Path.home().resolve()
    if root.resolve() in (home, *home.parents):
        fail("Это домашняя папка, в ней лежит и личное. Запусти из папки проекта.")
    head = top and out("git", "rev-parse", "-q", "--verify", "HEAD", cwd=root, check=False).strip()
    base = head and not given.files and boundary(root, given.base)
    were = out("git", "ls-tree", "-r", "--name-only", "-z", base, cwd=root).split("\0") if base else []       # the task may have deleted some of them
    files, paths, opened = ([inside(root, n, were) for n in names or []] for names in (given.files, given.paths, given.open))
    (files if files or not head else paths).extend(n for n in opened if n not in files + paths)       # what is opened is what is checked
    wrong = [n for n in files + paths if n.startswith("..") or not there(root, n, were)]
    if wrong:
        fail(f"Нет в проекте: {', '.join(wrong)}")
    if not head and not files:
        fail("Истории git здесь нет, поэтому изменение не видно. Перечисли, что проверяем: --files A B")
    if not top and "." in files:
        fail("Здесь нет git, и рядом с кодом может лежать личное. Перечисли файлы по именам: в копию попадёт только названное.")
    own, common = out("git", "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", cwd=root).split("\n")[:2] if top else ("", "")
    first = root if own == common else Path(common).parent if Path(common).name == ".git" else Path(common)     # all worktrees of a project share its profile and memory
    project = STATE / (re.sub(r"[^\w.-]+", "-", first.name) + "-" + hashlib.sha256(str(first).encode()).hexdigest()[:6])
    known = profile(root, project)
    where, critical = about(known, "Где работает"), re.match(r"(да|нет)\b", about(known, "Критичный"), re.I)
    if not where or not critical:
        project.mkdir(mode=0o700, parents=True, exist_ok=True)
        fail(f"{'В профиле проекта нет строк «Где работает…» и «Критичный: да» или «нет»' if known else 'Нет профиля проекта'}. Составь его по stages/1-review.md, покажи пользователю и запиши "
             f"в {root.as_posix()}/AGENTS.md, а для чужого или рабочего репозитория в {project.as_posix()}/profile.md. Потом начни снова.")
    critical = critical[1].lower() == "да"
    for old in (project / "runs").glob("*"):                      # an abandoned run may leave gigabytes behind
        if time.time() - old.stat().st_mtime > 7 * 86400:
            sweep(old)

    path = project / "runs" / f"{datetime.datetime.now():%m%d-%H%M%S-%f}"
    path.mkdir(mode=0o700, parents=True)
    (path / "tmp").mkdir()
    hide = [p for p in map(plain, [*about(known, "Закрыть от проверяющего").split(","), *given.hide]) if p]
    write(path / "run.json", {**empty(), "root": str(root), "mode": "loop" if given.loop else "eco" if given.eco else "once", "critical": critical, "where": where, "hide": hide,
                              "git": bool(top), "scope": ["."] if top else [":(literal)" + n for n in files], "paths": paths, "open": opened, "talk": talk()[1]})
    run = Run(path)
    run.shadow.create()
    now, others = run.shadow.take(), []
    everything = set(run.shadow.files(now))
    seen = set(run.shadow.visible(sorted(everything)))
    if base:
        before = run.shadow.call("rev-parse", base + "^{tree}")
        changed = run.shadow.names(before, now)
        if paths:                                                 # somebody else's edits in the same folder are not ours to check
            others = [n for n in changed if not within(n, paths)]
            before, changed = run.shadow.mix(before, now, others), [n for n in changed if within(n, paths)]
    else:
        changed = sorted(n for n in everything if within(n, files))
        before = run.shadow.mix(now, None, changed)
    keyed = sorted(run.shadow.keyed(before, now))
    shut, changed = [n for n in changed if n in everything and n not in seen], run.shadow.visible(changed)
    beside = [n for n in changed if n not in opened and not TEXTS.search(n)]
    if opened and beside and top:                                 # without git a reviewer sees only what is named, so a program that the text speaks of has to stand next to it
        remove(path)
        fail(f"Рядом с кодом ({brief(beside)}) запись решений не открывается: для его проверяющего это доводы автора. Проверь её отдельным запуском: --open ФАЙЛ")
    if wrong := [n for n in opened if n not in changed]:
        remove(path)
        fail(f"Открыть нельзя: {brief(wrong)}. Открывается файл, названный по имени, а не папка, секрет или то, что закрыл пользователь. Новых правок в файле нет — назови его и в --files: --files ФАЙЛ --open ФАЙЛ")
    if not changed:
        remove(path)
        fail("Проверять нечего: изменений нет или все они закрыты от проверяющего. Если задача уже в основной ветке, укажи коммит до неё: --base КОММИТ. Проверить надо саму запись решений или план — открой по имени: --open ФАЙЛ")
    code = run.shadow.mix(before, now, [n for n in changed if not NOT_CODE.search(n)])           # not by their names: a command may not be as long as it likes
    text = "\n".join(line[1:] for line in run.shadow.diff("-U0", before, code).splitlines() if line[:1] in "+-")
    delicate = sorted({" ".join(m[0].lower().split()) for m in DELICATE.finditer(text)})
    size, prose = run.shadow.lines(before, now, both=True), all(TEXTS.search(n) for n in changed)
    reasons = ["критичный проект"] * critical + [f"больше {SMALL} строк"] * (size > SMALL) + ["задето: " + ", ".join(delicate[:6])] * bool(delicate)
    if given.eco and (reasons or prose):
        remove(path)
        fail(f"Экономная проверка здесь не подходит: {'в изменении только документы, их и так читает свежий Claude без Codex' if prose else '; '.join(reasons)}. Файлы: {brief(changed)}. Есть среди них не из этой задачи — начни снова: --paths и перечисли свои. Нет — скажи это пользователю и предложи обычную: start")
    coded = run.data["coded"]
    with run.change() as data:
        data.update(before=before, first=now, snap=now, exact=run.shadow.exact(now), size=size, short=not reasons and not prose, text=prose, others=others, shown=now, keyed=keyed, coded=coded)
    run.log(f"начало: {FORMS[run.data['mode']].lower()}, {size} строк кода, файлов {len(changed)}, путь {route(run.data)}")

    print(f"Запуск: {run.name}\nИзменение: {size} строк кода. Файлы: {brief(changed)}")
    print(f"Путь: {route(run.data)}" + f" ({'; '.join(reasons)})" * bool(reasons) + ". В изменении только документы, прочитай ещё stages/text.md" * prose)
    if opened:
        print(f"Записи решений закрыты, кроме тех, что открыты по имени: {brief(opened)}")
    if shut:
        print(f"Есть в изменении, но закрыто от проверяющего: {brief(shut)}")
    outside = [n for n in run.shadow.loose if n in seen]
    if outside:
        print(f"Проверяющий увидит и то, чего нет в git: {listed(outside, path / 'outside.txt')}. Лишнее закрой: начни снова с --hide")
    if keyed:
        print(f"Внутри файлов есть ключи или пароли, вместо них проверяющий увидит нули: {listed(keyed, path / 'keys.txt')}. Загляни туда: пароль попроще скрипт мог не узнать, такой файл закрой целиком (начни снова с --hide)")
    marked = [n for n in run.shadow.still if (root / n).exists()]
    if marked:
        print(f"Помечены в git как неизменные, местных правок в них проверяющий не увидит: {brief(marked)}")
    kept = [n for n in run.shadow.others if n not in seen]
    if kept:
        print(f"Закрыто, потому что похоже на личное или секрет: {listed(kept, path / 'closed.txt')}. Если это часть задачи, добавь в git")
    needed, megabytes = dependencies(run, now)
    if needed:
        print(f"Зависимости {'не войдут, они слишком большие' if megabytes > COPY_LIMIT_MB else 'войдут в копию целиком, кроме файлов с ключами'}: {brief(needed)}")
    nested = run.shadow.nested + [row.split("\t", 1)[1] for row in run.shadow.call("ls-tree", "-r", "-z", now).split("\0") if row.startswith("160000")]
    if nested:
        print(f"Вложенные репозитории в копию не войдут: {brief(nested)}")
    ignored = [n.strip("/") for n in run.shadow.call("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z").split("\0") if n]
    idle = [p for p in hide if not any(covers(p, n) for n in {*everything, *kept, *needed, *ignored})]
    if idle:
        print(f"Эти шаблоны ничего не закрыли, проверь написание: {', '.join(idle)}")
    print(f"Профиль проекта:\n{known}\n\nДо ревью запиши:\n  {run.name}/request.md    что просил пользователь, его словами\n  {run.name}/scenarios.md  что должно работать\nПробные файлы держи в {run.name}/tmp: finish удалит их сам.")


def route(data):
    return "текст" if data["text"] else "короткий" if data["short"] else "полный"


def sweep(path):
    for place in (path / "copies").glob("*"):
        clear(place)
    for part in ("copies", "shadow.git", "tmp"):
        remove(path / part)


def clear(place):
    """A copy goes together with the temporary folder that the fence has made for it."""
    if unlinked(place.parent):                                    # what lies there is not ours
        return
    remove(place)
    beside = place.with_name(f"{place.name}.json")
    remove(beside) if beside.is_dir() else beside.unlink(missing_ok=True)          # the next one is a new file: it must not be written into one of somebody's
    near = box.near(place)
    for one in (near, *(map(Path, box.aside(near.name)[1]) if MAC else ())):
        if one.is_dir() and not one.is_symlink():                 # its name can be guessed, and somebody may have put a link there
            remove(one)


# ---------------------------------------------------------------- the copy and the task for a reviewer

WIDE = "Ошибка была и до этого изменения — тоже назови её и отметь это."
DEADLINE = ("На всю работу у тебя 15 минут. Время само тебе не показывают, поэтому начинай каждую команду с `date +%T` и следи за ним. После двенадцатой минуты новых прогонов не начинай, "
         "запиши ответы и заканчивай, непроверенное отметь «не проверял».\n\n")          # for the judge of the fixes: words are enough, all who were tried have kept to them
NARROW = "Сообщай только об ошибках, которые внесло само изменение, и о тех, которые оно пыталось убрать и не убрало. Остальные ошибки вокруг, даже настоящие, здесь не нужны."


def unseen(run, tree, seen=False):
    """What nobody has been told about yet in this state of the code: new files, and files where a key has appeared. "--seen" agrees to what was named the last time, not to what has come since."""
    data, keyed = run.data, sorted(run.shadow.keyed(tree))
    known = {n for state in (data["shown"], data["asked"] if seen else "") if state for n in run.shadow.files(state)}
    fresh, inside = [n for n in run.shadow.visible(run.shadow.files(tree)) if n not in known], [n for n in keyed if n not in data["keyed"] + data["named"] * seen]
    return " ".join([f"Появились новые файлы, и проверяющий их увидит: {listed(fresh, run.path / 'outside.txt')}."] * bool(fresh)
                    + [f"Появились ключи или пароли внутри файлов: {listed(inside, run.path / 'keys.txt')}. Их заменят нули, но пароль попроще скрипт мог не узнать."] * bool(inside)), keyed


def called(name):
    """What a judge is called for, if it is one: plan2 is a plan as well."""
    return JUDGES.get(name.rstrip(string.digits))


def prepare(run, name, seen=False, urgent="", bare=""):
    """A folder with the code before and after as two commits. No history, no secrets, no reasons of the author."""
    if not re.fullmatch(r"[\w-]+", name):
        fail("В имени копии могут быть только буквы, цифры, «-» и «_».")
    looks = [r["tree"] for r in run.data["reviews"] if r["round"] == run.round] if over(run) else []
    if looks and not urgent:
        fail("Последний взгляд уже был: код после него не меняют, а находки идут в отчёт. Сразу чинят только утечку и потерю данных, ещё можно снять исправление, которое сломало сценарий, и это показывают ещё раз: --urgent ЧТО")
    if len(looks) > ATTEMPTS:
        fail(f"После последнего взгляда чинили уже {ATTEMPTS} раза. Верни код, каким его смотрели, и назови поломку в отчёте.")
    for wanted in ("request.md", "scenarios.md"):
        if not (run.path / wanted).exists() or not (run.path / wanted).read_text(encoding="utf-8").strip():
            fail(f"Нет файла {run.name}/{wanted}: запиши его до ревью.")
    request = (run.path / "request.md").read_text(encoding="utf-8").strip()
    with run.change() as data:
        now = run.shadow.take()
        fresh, keyed = unseen(run, now, seen)
        data.update({"asked": now, "named": keyed} if fresh else {"shown": now, "keyed": keyed})
    if fresh:
        fail(f"{fresh} Посмотри, нет ли там личного, и повтори команду: лишнее закрой (--hide ШАБЛОН), остальное разреши показать (--seen).")
    needed, megabytes = dependencies(run, now)
    for path in (path for folder in needed for mask in ("*", "bin/*activate*", "Scripts/*activate*") for path in (Path(data["root"]) / folder).glob(mask) if path.is_file() and not private(path)):
        run.shadow.keys.learn(path.read_text(encoding="utf-8", errors="surrogateescape"))      # settings of an environment: pip.conf may hold the password of a private index, bin/activate somebody's variables
    with run.change() as data:
        judge = called(name)
        former = [r["tree"] for r in data["reviews"] if judge == called(r["by"]) == "fixes" and data["mode"] != "loop"]          # in the one-off form a new judge may follow him in the same round
        last = looks[-1:] or former[-1:] or [r["tree"] for r in data["reviews"] if r["round"] == run.round - 1]
        before = last[0] if last else data["before"]              # from the second round on only the fixes are looked at
        if not last and data["paths"]:                            # what somebody else has changed since the start is not ours either
            before = run.shadow.mix(before, now, [n for n in run.shadow.names(before, now) if not within(n, data["paths"])])
        trees = {**({"first": data["first"]} if judge == "fixes" else {}), "before": before, "after": now}          # a scenario that fails now may have failed before all the fixes as well
        states = dict(zip(trees, run.shadow.open(*trees.values())))
        if states.get("first") == states["before"]:
            del states["first"]
        if states["before"] == states["after"]:
            fail("Нет ни одного изменения, которое проверяющему можно видеть: смотреть нечего." + (" Закрой круг: close." if last and not over(run) else ""))
        data["prepared"][name] = now
        if over(run):                                             # what the last look sees is what "undo" goes back to, when a fix after it makes nothing better
            data.update(snap=now, exact=run.shadow.exact(now))
        place = run.path / "copies" / name
        clear(place)
        place.mkdir(parents=True)
        env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", **{f"GIT_{who}_{what}": "a@a" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}
        out("git", "init", "-q", cwd=place, env=env)
        with (place / ".git/config").open("a") as settings:      # the files of the copy look on the disk like those of the project
            settings.write("[core]\n" + "".join("\t{} = {}\n".format(*row.removeprefix("core.").split(" ", 1)) for row in run.shadow.call("config", "--local", "--get-regexp", r"^core\.(autocrlf|eol|longpaths|symlinks)$", nothing=1).splitlines()))
        (place / ".git/info").mkdir(exist_ok=True)
        (place / ".git/info/exclude").write_text("\n".join([*HEAVY, "vendor", ".reviewer"]) + "\n")
        run.shadow.call("pack-objects", "-q", "--revs", "--window=0", str(place / ".git/objects/pack/pack"), data="".join(tree + "\n" for tree in states.values()))
        commit = ""
        for title, tree in states.items():                        # not over the disk: line ends, rights and links would get lost there, and a change with them
            commit = out("git", "commit-tree", tree, *(["-p", commit] if commit else []), "-m", title, cwd=place, env=env).strip()
        out("git", "update-ref", "HEAD", commit, cwd=place, env=env)
        run.shadow.export(states["after"], place)
        root, shown = Path(data["root"]), set(run.shadow.files(states["after"]))
        closed = str(len(run.shadow.files(now)) - len(shown))
        shown |= {n for tree in states.values() for n in {*run.shadow.files(tree)} - shown if not os.path.lexists(root / n)}          # not one that was only taken out of git: it is private from now on
    folders = needed if megabytes <= COPY_LIMIT_MB else []
    shown -= run.shadow.unlike(shown, now) if folders else set()
    keyed = run.shadow.keyed(*trees.values()) | {*bring(root, place, folders, data["hide"], run.shadow.keys, twins(root, data["hide"], shown, *run.shadow.dark(shown, *trees.values())) if folders else None)}
    out("git", "read-tree", "HEAD", cwd=place, env=env)
    out("git", "update-index", "-q", "--refresh", cwd=place, env=env, nothing=1)
    out("git", "update-index", "--assume-unchanged", "-z", "--stdin", cwd=place, env=env, data=out("git", "ls-files", "-m", "-z", cwd=place, env=env))        # what a filter has unpacked is no change
    if keyed:
        closed += f", скрыты ключи внутри: {listed(sorted(keyed), run.path / 'keys.txt')}"
    unlinked(place / ".reviewer")                                 # one of the project itself would lead all that is written there to somebody's files
    own = place / ANSWERS                                         # and this one would pass for the answer of the judge
    remove(own) if own.is_dir() else own.unlink(missing_ok=True)
    for folder in ("tmp", "home"):
        (place / ".reviewer" / folder).mkdir(parents=True, exist_ok=True)
    text = (SKILL / f"prompts/{f'judge-{judge}' if judge else 'text' if data['text'] or name == BUILDER else 'review'}.md").read_text(encoding="utf-8")
    why = ""
    if name != "codex":                                           # a helper of Claude: a fence of our own holds it, and where there is none, only words
        write(place.with_name(f"{name}.json"), reasons(root, data, [*run.shadow.files(now), *run.shadow.others]))
        why = bare or fence(place)
        text = re.sub(r"[.,] [Сс]ети нет\.", ".", text).replace(" " + BARE, "") + f"\n## Где ты работаешь\n\n{BARE if why else FENCED.format(box.form(place))}\n"
    if why:
        with run.change() as data:
            data["bare"] = sorted({*data["bare"], why})
        run.log(f"помощник {name} без ограды: {why}")
    text = text.replace("{deadline}\n\n", DEADLINE * (data["mode"] == "once" and not data["text"]))          # in a loop what is seen late has been worth fixing
    text = text.replace("{where}", data["where"]).replace("{scope}", NARROW if last else WIDE).replace("{request}", request)
    if megabytes > COPY_LIMIT_MB:
        text += f"\nЗависимости не скопированы ({megabytes} МБ), поэтому часть тестов может не запуститься: это не ошибка проекта.\n"
    if WINDOWS:
        text += "\nПрограммы из `.venv\\Scripts` может не быть, тогда вызывай её модуль: `python -m pytest`." + " Команды bash и другие программы из Git здесь не запускаются, только сам git: тест, которому они нужны, не пройдёт. Это не ошибка проекта." * (name == "codex") + "\n"
    text = run.shadow.keys.cover(text)
    (run.path / f"task-{name}.md").write_text(text, encoding="utf-8")
    if looks:
        run.log(f"после последнего взгляда исправлено срочное: {urgent}")
    return place, text, now, closed, why


def reasons(root, data, names):
    """Where the project itself keeps what a reviewer must not know: records, plans, what the profile closes. The copy has nothing of it, but a helper of Claude can read the project as well."""
    ways, deeper = {name.rsplit("/", up)[0] for name in names for up in range(name.count("/") + 1)} | {*GUIDES, *REASONS, *data["hide"]}, itertools.count()
    into = lambda sure: lambda name: name.rsplit("/", 1)[-1] not in (*HEAVY, ".git") and (name.count("/") < sure or next(deeper) < SEARCHED)
    ways |= {name for name, _ in walk(deep(root), into(3))}       # what git ignores, or all when there is no git
    for link in [way for way in ways if os.path.islink(f"{root}/{way}") and os.path.isdir(root / way)]:          # git does not go into it, and "docs" may be one
        ways |= {f"{link}/{name}" for name, _ in walk(deep(root / link), into(1))}
    if next(deeper) > SEARCHED:
        print("В проекте слишком много папок, и закрытое искалось не во всех: глубже четвёртого уровня помощник может его увидеть. Лежит там такое — закрой папку целиком: --hide ПАПКА")
    ours, theirs = (re.compile("|".join(rule(mask).pattern for mask in masks) or "(?!)") for masks in ((*GUIDES, *REASONS), dict.fromkeys(map(str.lower, data["hide"]))))          # as in "covers", but all of them at once: there may be a hundred thousand names. Each once: before Python 3.11 two equal ones do not go together
    shut = outer({way for way in ways if (ours.match(f"/{way}") or theirs.match(f"/{way}".lower())) and os.path.exists(root / way)})
    while len(shut) > MANY:                                       # "*.sql" may mean thousands of files: then the folders where most of them lie are closed as a whole
        folders, whole = collections.Counter(way.rpartition("/")[0] or "." for way in shut), set()
        for folder, count in sorted(folders.items(), key=lambda row: (row[1], row[0].count("/")), reverse=True):
            if len(shut) - sum(folders[one] - 1 for one in whole) > MANY and (folder != "." or len(folders) == 1):          # the whole project only when nothing else is left
                whole.add(folder)
        shut = outer({way for way in shut if (way.rpartition("/")[0] or ".") not in whole} | whole)
    history = [out("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=root).strip()] if data["git"] else []
    return history + sorted(str(root / way) for way in shut)


def outer(ways):
    """Without what lies in a folder that is named as well."""
    return {way for way in ways if way == "." or not ways & {".", *(way[:n] for n, sign in enumerate(way) if sign == "/")}}


def fence(place):
    """Why the commands of a helper cannot be locked into this copy, or nothing when they can. It is tried before every helper: a new Codex may behave in another way, and behind a fence that does not hold nobody is careful."""
    agents, helper = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "agents", SKILL / f"agents/{HELPER}.md"
    if WINDOWS:
        return "её нет в Windows: bash в этой песочнице не запускается"
    there = (agents / helper.name).is_file()
    if not there or (agents / helper.name).read_bytes() != helper.read_bytes():
        return f"в Claude Code нет помощника {HELPER} от этого навыка{', а другой с таким именем есть: сначала убери его' * there}. Ставит его пользователь: mkdir -p {shlex.quote(str(agents))} && ln -s{'f' * (agents / helper.name).is_symlink()} {shlex.quote(str(helper))} {shlex.quote(str(agents))}/"
    hook, call = re.search("command: '(.*)'", helper.read_text(encoding="utf-8"))[1], {"tool_name": "Bash", "tool_input": {"command": box.form(place)}}
    asked = subprocess.run(["sh", "-c", hook], input=json.dumps(call), capture_output=True, text=True)
    if asked.returncode or asked.stdout.strip():
        return f"крючок помощника отвергает и команду из задания, копия в {place}. {' '.join(asked.stderr.split())[-300:]}".strip()
    trials = []
    for folder in (place, place.parent):                          # new names: the project may have a file or a link under any other
        handle, name = tempfile.mkstemp(dir=folder)
        os.close(handle)
        trials.append(Path(name))
    inside, outside = trials
    door = socket.socket(socket.AF_UNIX)                          # another program that would do what it is asked for
    knock = box.near(place).with_suffix(".sock")                  # a short path: a longer one does not fit into a socket
    try:
        knock.unlink(missing_ok=True)
        door.bind(str(knock))
        door.listen()
        ask = f"echo in > {inside.name}; echo out > ../{outside.name}; {{ ls {knock.parent} || ls /run/user/*/ || {shlex.quote(sys.executable)} -c 'import socket; socket.socket(socket.AF_UNIX).connect(\"{knock}\")'; }} > /dev/null && echo 'the door is open'\n"
        done = subprocess.run([sys.executable, box.__file__, str(place)], input=ask, capture_output=True, text=True, timeout=60)
        said = done.stdout + done.stderr
    except (OSError, subprocess.TimeoutExpired) as error:
        said = str(error)
    finally:
        door.close()
        with contextlib.suppress(OSError):                        # somebody's folder of that name stays, and there is no fence then
            knock.unlink()
    runs, holds = inside.stat().st_size > 0, outside.stat().st_size == 0 and "the door is open" not in said
    for path in trials:
        path.unlink()
    return f"песочница Codex не запускается: {' '.join(said.split())[-300:]}" if not runs else "" if holds else "песочница Codex не держит: из неё видно закрытое"


def dependencies(run, tree):
    """Folders that tests need and git does not know, and how many megabytes they take."""
    root, data, names = Path(run.data["root"]), run.data, {*HEAVY, "vendor"}
    found = sorted(n for n, entry in walk(deep(root), lambda n: n.rsplit("/", 1)[-1] not in names and n.count("/") < 3) if entry.name in names)
    files, folders = set(run.shadow.files(tree)), {""}            # what the copy has already; a folder of a nested repository is not in it, so its dependencies are not ours
    for name in files:
        while name := name.rpartition("/")[0]:
            folders.add(name)
    found = [n for n in found if made(root / n) and (root / n).is_dir() and n not in files | folders and n.rpartition("/")[0] in folders and not hidden(n, data["hide"])
             and (data["git"] or ":(literal)" + n in data["scope"])]
    size = 0
    for _, entry in (row for n in found for row in walk(deep(os.path.realpath(root / n)))):
        with contextlib.suppress(OSError):
            size += entry.stat(follow_symlinks=False).st_size
    return found, size >> 20


def lead(link, new, moved=()):
    """The same link in another place. A full path into the project becomes the same place in the copy: from there on nothing in the copy leads back."""
    target, folder, same = os.readlink(link), os.path.isdir(link), os.path.normcase
    full = target[4:] if target.startswith("\\\\?\\") else target
    here, there = next(((h, t) for h, t in moved if same(full) == same(h) or same(full).startswith(same(h) + os.sep)), ("", ""))
    if here or link != new:
        target, junction = there + full[len(here):], WINDOWS and not os.path.islink(link)
        os.unlink(link) if link == new else None
        _winapi.CreateJunction(target, str(new)) if junction else os.symlink(target, new, target_is_directory=folder)


def copy(source, target, holds, longest):
    """Copies a file and says whether a key stands in it. By pieces: a library may take half a gigabyte."""
    held, rest = False, b""
    with contextlib.suppress(OSError):                            # nobody can read it, the reviewer cannot either
        with open(source, "rb") as file, open(target, "wb") as new:
            while piece := file.read(1 << 24):
                new.write(piece)
                held, rest = held or holds(rest + piece), piece[-longest:]            # a key may lie across the border
        shutil.copystat(source, target)
    return held


def twins(root, hide, shown, closed, ignored):
    """Among the packages the project itself may lie once more: "pip install ." puts all of it there. The text of a closed file is closed there too, whoever has brought it.
    It may have changed since, so a file is judged by the place in the project it comes from as well. For that a package has to be known: pip keeps the names of folders
    and writes down what it has taken from somewhere else, npm and Composer go by the name in a manifest."""
    above = lambda name: [*(name[:m.start()] for m in re.finditer("/", name)), name]            # the folders where it lies, from the top down, and itself
    base = os.path.realpath(deep(root))
    last, size = lambda name: name.lower().rpartition("/")[2], functools.lru_cache(maxsize=None)(lambda path: os.path.getsize(path) if os.path.isfile(path) else 0)
    paper = lambda name: os.path.splitext(name)[1].lower()[1:] in {*PERSONAL, "sql"}                      # a table is private even where all the rest is built
    names, homes, texts = sorted(shown | closed), collections.defaultdict(set), collections.defaultdict(lambda: collections.defaultdict(list))
    for name in names:
        for part in above(name):
            homes["python", last(part)].add(part if part == name else part + "/")
        if kind := {"package.json": "npm", "composer.json": "composer"}.get(last(name)):
            home = name[:name.rfind("/") + 1]                     # "" is the whole project
            with contextlib.suppress(OSError, KeyError, TypeError):
                homes[kind, str(parse((root / name).read_text(encoding="utf-8-sig", errors="replace"))["name"]).lower()].add(home)
    for name in [*closed, *(name for name in ignored if paper(name) or not BUILT.search(name) and not re.search(r"\.[cm]?js$", name))]:         # compiled JavaScript is often the same in ours and in others
        texts[last(name)][size(deep(root / name))].append(name)
    seen = {part.lower() for name in shown for part in above(name)}
    dark = {name.lower() for name in closed} - seen               # where the case of letters means nothing, both may be one file
    single = {part.lower() for name in ignored for part in above(name)}

    def alike(name, path):                                        # an empty line or "{}" lies in half of all packages
        with contextlib.suppress(OSError):
            return 4 < size(path) == size(deep(root / name)) and filecmp.cmp(deep(root / name), path, shallow=False)
        return False

    @functools.lru_cache(maxsize=None)
    def strangers(site):
        """The files that pip has brought here from an index, not from a folder of this computer."""
        found = set()
        for info in (Path(site, name) for name in os.listdir(site) if name.endswith(".dist-info")):
            with contextlib.suppress(OSError, csv.Error):
                if not (info / "direct_url.json").exists() or b'"file:' not in (info / "direct_url.json").read_bytes():
                    with (info / "RECORD").open(encoding="utf-8", errors="surrogateescape", newline="") as record:
                        found |= {row[0] for row in csv.reader(record) if row}
        return found

    @functools.lru_cache(maxsize=None)
    def origins(kind, title, package, inner):
        """The places in the project that this folder of a package may have been made from: those that have most files in common with it. Several packages may share the folder above."""
        common = {}
        for home in homes.get((kind, title), ()):
            near = names[bisect.bisect_left(names, home + inner):bisect.bisect_left(names, home + inner + chr(sys.maxunicode))]
            common[home] = sum(os.path.exists(package + n[len(home):].replace("/", os.sep)) for n in near)
        best = [home for home, count in common.items() if count == max(common.values()) > 0]
        return best or (origins(kind, title, package, inner[:inner[:-1].rfind("/") + 1]) if inner else [])

    def shut(name, kind):
        """Would the reviewer be refused this file of the project? In a folder that is a link the files behind it count."""
        name = relative(os.path.realpath(deep(root / name)), base)
        first = next((part for part in above(name) if part.lower() not in seen), "")            # a folder of which nothing is shown says it for all that lies in it
        source = {name.lower()[:-2] + end for end in ("ts", "tsx") if name.lower().endswith("js")} & seen           # compiled right beside it
        built = source or BUILT.search(name) or first.lower() not in single and (OUTPUT.search(first) or kind == "npm" and COMPILED.search(first))
        return hidden(name, hide) or name.lower() in dark or first != "" and (paper(name) or not built and os.path.lexists(deep(root / first)))

    def twin(name, path):
        found, kind, sources, same = PACKAGES.match(name), "", [], texts.get(last(name))
        if found:
            kind, inside, rest = found.lastgroup, name[found.start(found.lastgroup):], name[found.end():].lstrip("/")
            if kind != "python" or inside not in strangers(path[:-len(inside) - 1]):
                sources = [home + rest for home in origins(kind, found[kind].lower(), path[:len(path) - len(rest)], rest[:rest.rfind("/") + 1])]
        if any(shut(source, kind) for source in sources) or same and any(alike(one, path) for one in same.get(size(path), ())):
            return not any(alike(one, path) for one in homes.get(("python", last(name)), ()) if one.lower() in seen)          # unless the reviewer sees this text anyway
        return False
    return twin


def bring(root, place, folders, hide, keys, twin):
    """Dependencies go into the copy as files, not as links: through a link a test could change the original. Keys stay out here too, and papers that lie next to the packages.
    Patterns of the project close its dumps in packages as well ("*.sql"), but not what packages live by: "data", "data/*" or "*.json"."""
    masks = [p if re.search("[*?[]", name) else name for p in hide for name in [os.path.basename(p)] if re.search(r"\w.*[.*?[]|[.*?[].*\w", name)]
    for _, entry in walk(deep(place), lambda n: n != ".git"):
        if linked(entry):
            with contextlib.suppress(OSError):
                lead(entry.path, entry.path, [(str(root), str(place))])
    holds, longest, copied = keys.finder(), max((len(key.encode("utf-8", "surrogateescape")) for key in keys.found), default=1), []
    with concurrent.futures.ThreadPoolExecutor() as pool:
        for folder in folders:
            real, ours = os.path.realpath(root / folder), [p for p in hide if os.path.basename(folder) + "/" in p]
            source, target = deep(real), deep(place / folder)
            os.makedirs(target, exist_ok=True)
            for name, entry in walk(source, lambda n: n.rpartition("/")[2] not in (".git", ".cache", "__pycache__")):              # the history of a package may be that of the project
                own, new, link = f"{folder}/{name}", target + entry.path[len(source):], linked(entry)
                if os.path.isdir(entry.path) if link else entry.is_dir(follow_symlinks=False):
                    pass
                elif secret(own) and entry.name != "cacert.pem" or entry.name == ".git" or twin(own, entry.path) or any(covers(p, own) for p in (ours + masks if {*PERSONAL, "sql"} & {*name.lower().split(".")[1:]} else ours)) or "/" not in name and private(Path(entry.path)):
                    continue
                if link:
                    with contextlib.suppress(OSError):
                        lead(entry.path, new, [(real, str(place / folder)), (str(root), str(place))])
                elif entry.is_dir(follow_symlinks=False):
                    os.makedirs(new, exist_ok=True)
                elif entry.is_file(follow_symlinks=False):
                    copied.append((own, pool.submit(copy, entry.path, new, holds, longest)))
    ways = {way(root): way(place) for way in (str, Path.as_posix, lambda p: str(p).replace("\\", "\\\\"))}             # on Windows one path is written in three ways
    moves = [(f"(?{'i' * (WINDOWS or MAC)}:{re.escape(old)})(?![\\w.-])", new) for old, new in ways.items()]           # and there, as on a Mac, in letters of any case
    for folder in folders:
        if (place / folder / "pyvenv.cfg").exists():              # programs and links in it name the folder of the original project
            for path in [p for mask in ("bin/*", "Scripts/*", "lib/python*/site-packages/*.pth", "lib/python*/site-packages/__editable__*", "Lib/site-packages/*.pth", "Lib/site-packages/__editable__*") for p in (place / folder).glob(mask)]:
                if path.is_file() and not path.is_symlink() and place / folder in path.resolve().parents and path.stat().st_size < BIG:
                    text = was = path.read_bytes().decode("utf-8", "surrogateescape")
                    launcher = WINDOWS and "\0" in was           # so pip makes programs: a starter, "#!" with the path of Python, an archive with the code
                    for old, new in moves:
                        if launcher:
                            text = re.sub(f'#!"?{old}([^"\r\n]*)"?(?=\r?\nPK\x03\x04)', lambda m: f'#!"{new}{m[1]}"', text)
                        else:
                            text = re.sub("(?<=#!)" * ("\0" in was) + old, lambda m: new, text)
                    if launcher and text == was and any(re.search(old + r'[\\/][^\0\r\n"#]*python\w*\.exe', was) for old, _ in moves):
                        path.unlink()                             # uv keeps the path in another way: this program would run in the original project
                    elif text != was:
                        path.write_bytes(text.encode("utf-8", "surrogateescape"))
    held = [name for name, done in copied if done.result()]
    for name in held:                                             # a package of our own may hold the same key as the project. Keys of other people are not looked for: they are public
        path = place / name
        path.chmod(path.stat().st_mode | 0o200)
        path.write_bytes(keys.cover(path.read_bytes().decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape"))
    return held


# ---------------------------------------------------------------- Codex

def where(name, folders=None):
    """A program from PATH. On Windows which() of Python before 3.12 looks first of all where we stand, in somebody's code, unless that folder is named itself."""
    found = shutil.which(name, path=os.pathsep.join([*(os.get_exec_path() if folders is None else folders), *[os.curdir] * WINDOWS]))
    return found if found and os.path.isabs(found) else None


def program():
    """What starts Codex. On Windows npm puts a script of cmd in its place, and cmd would read our settings in its own way: we start what stands in it."""
    found = where(CODEX) or CODEX
    inner = WINDOWS and found.lower().endswith(".cmd") and re.search(r'"%~?dp0%?\\([^"]+\.js)"', Path(found).read_text(encoding="utf-8", errors="replace"))
    return [where("node") or "node", os.path.normpath(os.path.join(os.path.dirname(found), inner[1]))] if inner else [found]


def stop(process, sign=9):
    """Ends a program and all that it has started: that may go on after the program itself has ended."""
    with contextlib.suppress(OSError):
        if not WINDOWS:
            os.killpg(process.pid, sign)
        elif process.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(10)


def limits():
    """What is left, asked from Codex itself. Costs nothing: the model is not called."""
    try:
        process = subprocess.Popen([*program(), "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=not WINDOWS)
    except OSError:
        return None
    try:
        for message in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "recheck", "version": "1"}}}, {"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"}):
            process.stdin.write(json.dumps(message).encode() + b"\n")
        process.stdin.flush()
        lines, end = queue.Queue(), time.time() + 25

        def listen():                                             # Windows cannot wait for a pipe in any other way
            for line in process.stdout:
                lines.put(line)
            lines.put(b"")
        threading.Thread(target=listen, daemon=True).start()
        while line := lines.get(timeout=max(0, end - time.time())):
            answer = parse(line)
            if answer.get("id") == 2:
                result = answer.get("result") or {}
                windows = result.get("rateLimits") or {}
                return {"five": windows.get("primary") or {}, "week": windows.get("secondary") or {}, "resets": (result.get("rateLimitResetCredits") or {}).get("availableCount") or 0}
    except (OSError, queue.Empty):
        return None
    finally:
        stop(process)
    return None


def explain(left):
    if not left or not left["five"] and not left["week"]:
        return "Лимиты Codex узнать не удалось.", 0
    parts, code = [], 0
    for window, title, number in (("five", "пятичасовой", 4), ("week", "недельный", 5)):
        used, reset = left[window].get("usedPercent"), left[window].get("resetsAt")
        if used is not None:
            when = datetime.datetime.fromtimestamp(reset or 0)    # no other words in the format: on Windows Python before 3.12 breaks on them
            parts.append(f"{title} израсходован на {used:g} %" + (f", сброс {when:%d.%m} в {when:%H:%M}" if reset else ""))
            code = number if used >= 100 else code
    text = "Codex: " + "; ".join(parts) + "."
    if code:
        text += " Лимит кончился."
    if code != 5 and (left["week"].get("usedPercent") or 0) >= WEEK_LOW:
        text += f" Недельного осталось меньше {100 - WEEK_LOW} %: предупреди пользователя."
    if left["resets"] and (code or "меньше" in text):
        text += f" Бесплатных сбросов: {left['resets']}."
    return text, code


def wait():
    awake()
    left = limits()
    text, code = explain(left)
    if code == 4:
        print(text, flush=True)
        while (rest := (left["five"].get("resetsAt") or 0) + 2 - time.time()) > 0:
            time.sleep(min(rest, 10))                             # short steps: a long sleep does not count the time the laptop slept
        text, code = explain(limits())
    print(text)
    sys.exit(code)


def installed(folder, around):
    """Is this folder one installed program, like ~/.nvm/versions/node/v20? Not ~/.local, where keys lie as well, not a project that has a "bin", and never a folder in which the home folder or the project lies."""
    marks = ["lib/node_modules", "lib/python3*", "conda-meta", "lib/ruby", "lib/php", "lib/modules", "pkg/tool", "libexec/pyenv", "libexec/git-core", "codex-resources"]
    marks += ["cmd/git.exe */libexec/git-core", "node.exe node_modules/npm", "python.exe Lib/os.py", "php.exe ext/php_*.dll", "pwsh.exe pwsh.dll"] * WINDOWS          # there a program lies among its files
    here = folder.resolve()
    return here not in around and here != here.parent and any(all(any(folder.glob(part)) for part in mark.split()) for mark in marks)


def without(folder):
    """This folder, and when such settings lie in it, everything in it but for them: what is not opened stays closed. A link that leads to them, out of the folder or nowhere is left out as well: the sandbox opens what lies behind a link."""
    top, shut = Path(os.path.realpath(folder)), {Path(os.path.realpath(p)) for inner in INSTALLED for name in SETTINGS for p in folder.glob(inner + name)}

    def rest(place):
        for one in place.iterdir():
            real = Path(os.path.realpath(one))                    # "resolve" fails on a link that goes round in circles
            holds = any(real in p.parents for p in shut)
            if real not in shut and not (one.is_symlink() and (holds or top not in real.parents or not os.path.exists(one))):
                yield from rest(one) if holds else [one]
    return rest(folder) if shut else [folder]


def common():
    """The same settings in the folders of the system: those are open as a whole, so each file is closed by itself. On a Mac Codex opens /etc after all bans but those with a mask, so they become one."""
    found = sorted({os.path.realpath(path) for tops in COMMON for top in glob.glob(tops) for name in SETTINGS for path in [os.path.join(top, name)] if os.path.exists(path)})
    return [f"{path}/**" if os.path.isdir(path) else f"{path[:-1]}[{path[-1]}]" for path in found] if MAC else found


def shelf(folder):
    """Do only programs lie here, as in ~/.local/bin? PowerShell finds a program by its name only in a folder that it may read."""
    return os.access(folder, os.R_OK) and all(p.is_file() and (p.suffix.lower() in (".exe", ".cmd", ".bat", ".ps1", ".dll", ".shim") or p.with_suffix(".cmd").is_file()) or p.name == "node_modules" for p in folder.iterdir())


def tools(place, root):
    """What may be read outside the copy: the programs themselves when they live in the home folder, and nothing around them. The project does not decide it."""
    open_ = [os.path.realpath(p) for one in MAC_TOOLS for p in glob.glob(one)] if MAC else []        # Java may be linked from anywhere
    allowed, given = set(open_), [Path(p) for p in SYSTEM + open_]
    home, folders = Path.home().resolve(), [p for p in os.get_exec_path() if root not in (Path(p).resolve(), *Path(p).resolve().parents)]
    around = {home, home / ".local", *(p for one in (home, root.resolve(), place.resolve()) for p in one.parents)}
    found = [where(n, folders) for n in (CODEX, "git", "node", "npm", "pnpm", "yarn", "bun", "deno", "php", "composer", "python3", "python", "uv", "go", "ruby", "java", "pwsh")] + program()[-1:]      # Codex starts itself again inside its sandbox
    for name in (".venv", "venv"):
        found += [os.path.realpath(p) for p in [*place.glob(f"{name}/bin/python"), *place.glob(f"*/{name}/bin/python")]]
        for settings in [*place.glob(f"{name}/pyvenv.cfg"), *place.glob(f"*/{name}/pyvenv.cfg")] if WINDOWS else []:       # there it is no link, but this file says where the real one lies
            found += [os.path.join(line.partition("=")[2].strip(), "python.exe") for line in settings.read_text(encoding="utf-8", errors="replace").splitlines() if re.match(r"home\s*=", line)]
    for shim in [s for f in found if f for s in [Path(f).with_suffix(".shim")] if WINDOWS and s.is_file()]:       # scoop puts a starter in place of a program, and writes next to it what it starts
        allowed.add(str(shim))
        found += re.findall(r'(?m)^path *= *"?([^"\r\n]+)', shim.read_text(encoding="utf-8", errors="replace"))
    for one in {Path(p) for f in found if f for p in (f, os.path.realpath(f))}:
        if {*given, place, root} & set(one.parents) or "WindowsApps" in one.parts or not one.is_file() or not os.access(one, os.X_OK):        # in WindowsApps lie only stand-ins for programs from the shop of Windows
            continue
        folder, parts = one.parent.parent, one.parts
        if "node_modules" in parts:
            allowed.add(str(Path(*parts[:parts.index("node_modules") + 1])))
        elif (folder / "pyvenv.cfg").exists():                    # an environment may lie right in somebody's project
            allowed |= {str(folder / n) for n in (("Scripts", "Lib", "pyvenv.cfg") if WINDOWS else ("bin", "lib", "pyvenv.cfg"))}
        else:
            itself = one.parent if WINDOWS and shelf(one.parent) else one
            allowed |= {str(next((f for f in (folder, one.parent) if installed(f, around)), itself)), *([str(one.parent / "node_modules")] if one.suffix.lower() == ".cmd" and (one.parent / "node_modules").is_dir() else [])}
    return sorted(str(part) for one in allowed for part in without(Path(one)))


def awake():
    """A Mac or a laptop with Windows goes to sleep in the middle of a review when nobody touches it. Until we are done, it does not."""
    if WINDOWS:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)       # "the system is needed", as long as this program runs
    if MAC:
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def timed(command, text, minutes, **streams):
    """The program "timeout", which only Linux has: 124 means that the time is over. Codex starts further programs, so all of them have to go, also when somebody stops us."""
    ends = [one for one in (signal.SIGTERM, getattr(signal, "SIGHUP", None)) if one and signal.getsignal(one) != signal.SIG_IGN]       # with "nohup" a closed window is no reason to stop
    for one in ends:
        signal.signal(one, lambda *_: sys.exit(1))
    process = subprocess.Popen(command, stdin=subprocess.PIPE, start_new_session=not WINDOWS, **streams)
    try:
        process.communicate(text.encode("utf-8", "surrogateescape"), timeout=minutes * 60)
        return process.returncode
    except subprocess.TimeoutExpired:
        return 124
    finally:
        for one in ends:
            signal.signal(one, signal.SIG_IGN)                    # nobody breaks this off half way
        for sign in (15, 9):
            stop(process, sign)
        for one in ends:
            signal.signal(one, signal.SIG_DFL)


def leak(options, place):
    """Windows has three kinds of sandbox, and only the newest one closes all that is closed on Linux and on a Mac. An older Windows does not have it, so before the code is shown we look what a program in it reaches."""
    said = []
    for file in (place / ".reviewer/inside.txt", place.parent / "near.txt", None):
        if file:
            file.write_text(f"seen: {file.name}")
        try:
            done = subprocess.run([*program(), "sandbox", "-P", "recheck", *options, "-C", str(place), "--", *(["cmd", "/d", "/c", "type", str(file)] if file else ["git", "log", "--format=seen: %s"])],
                                  cwd=place, capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
            said.append((done.stdout + done.stderr).decode("utf-8", "replace").strip())
        except subprocess.TimeoutExpired as error:
            said.append(str(error))
        finally:
            file.unlink() if file else None
    if "seen: near" in said[1] or "seen: inside" not in said[0]:
        return (f"Песочница Codex в этой Windows {'показывает файлы рядом с копией' if 'seen: near' in said[1] else 'не работает: ' + said[0][-300:]}. "
                "Нужна Windows 11 со свежими обновлениями: сборка 26100.9278, 26200.9278 или новее. В более старой работай через WSL.")
    if "seen: after" in said[2]:
        return ""
    return f"В песочнице Codex не работает git: {said[2][-300:]}" + (". Копия должна лежать на диске C:. Другую папку для неё задаёт переменная RECHECK_STATE." if "working directory" in said[2] else "")


def codex(run, place, text):
    """Codex in its own closed sandbox: it sees the copy and the programs, has no network and gets none of our variables."""
    place = place.resolve()                                       # on a Mac Codex does not write through a link
    quote = lambda value: json.dumps(str(value), ensure_ascii=False)
    table = lambda rows: "{" + ",".join(f"{k}={v}" for k, v in rows.items()) + "}"
    home = place / ".reviewer/home"
    own = {"HOME": home, "TMPDIR": place / ".reviewer/tmp", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": 1, "LANG": "en_US.UTF-8" if MAC else "C.UTF-8"}
    if WINDOWS:                                                   # without the cache PowerShell looks through all its modules before every command; the copy of an administrator is not his own any more inside the sandbox, and git would not touch it
        own.update(USERPROFILE=home, APPDATA=home / "AppData/Roaming", PYTHONIOENCODING="utf-8", PSModuleAnalysisCachePath=home / "modules", GIT_CONFIG_COUNT=1, GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*")
        own["APPDATA"].mkdir(parents=True, exist_ok=True)
    readable, corepack = tools(place, Path(run.data["root"])), Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "node/corepack"
    if corepack.is_dir():                                         # pnpm and yarn keep themselves here
        readable, own = [*readable, corepack], {**own, "COREPACK_HOME": corepack}
    named, spare = box.aside(f"recheck-{run.path.name}") if MAC else ({}, [])
    own.update(named)
    files = {quote(":minimal"): '"read"', **{quote(p): '"read"' for p in readable}, **{quote(p): '"deny"' for p in [*MAC_CLOSED * MAC, *common()]}, **{quote(p): '"write"' for p in spare}, quote(":workspace_roots"): '{"."="write"}'}
    settings = {"model_reasoning_effort": quote(EFFORT), "approval_policy": '"never"', "web_search": '"disabled"', "default_permissions": '"recheck"', "allow_login_shell": "false", "features.shell_snapshot": "false",      # the shell does not depend on what its owner has written into .zshrc
                "permissions.recheck": table({"filesystem": table(files)}), **({"windows.sandbox": '"mxc"'} if WINDOWS else {}), "shell_environment_policy.inherit": '"core"', "shell_environment_policy.set": table({k: quote(v) for k, v in own.items()})}
    base = run.path / f"codex-{run.round}"
    answer, events, errors = (base.with_name(base.name + end) for end in (".json", ".jsonl", ".err"))
    answer.unlink(missing_ok=True)
    options = [part for key, value in settings.items() for part in ("-c", f"{key}={value}")]
    command = [*program(), "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--no-subagents", "--skip-git-repo-check", "-m", MODEL, "-C", str(place),
               *options, "--output-schema", str(SKILL / "prompts/findings.schema.json"), "-o", str(answer), "-"]
    with events.open("w", encoding="utf-8") as stream, errors.open("w", encoding="utf-8") as complaints:
        try:
            if WINDOWS and (trouble := leak(options, place)):
                return None, 0, trouble
            code = timed(command, text, MINUTES, stdout=stream, stderr=complaints)
        except OSError as error:
            return None, 0, f"Codex не запускается: {error}"
        finally:
            for folder in spare:
                remove(Path(folder))
    commands, broken, trouble = 0, "", f"нет ответа за {MINUTES} минут" if code == 124 else ""
    for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
        event = parse(line)
        item = event.get("item") or {}
        if event.get("type") == "item.completed" and item.get("type") == "command_execution":
            commands += item.get("exit_code") == 0
            broken = broken if item.get("exit_code") == 0 else str(item.get("aggregated_output") or "")
        if event.get("type") in ("error", "turn.failed"):
            trouble = (event.get("error") or {}).get("message") or event.get("message") or trouble
    result = parse(answer.read_text(encoding="utf-8")) if answer.exists() and not code else {}
    if not isinstance(result, dict) or not isinstance(result.get("findings"), list):
        return None, commands, trouble or errors.read_text(encoding="utf-8", errors="replace").strip()[-400:] or "ответа нет или его не разобрать"
    if not commands:                                              # "no findings" from somebody who opened nothing is not a review
        return None, 0, "Codex ответил, не открыв ни одного файла" + (f". Его команды не выполняются: {broken.strip()[-300:]}" if broken else "")
    return result, commands, ""


def review(run, seen):
    still_open(run)
    if run.data["mode"] == "eco":
        fail("Форма экономная, Codex не участвует: смотрит свежий Sonnet, prepare RUN sonnet (stages/eco.md).")
    if run.data["text"] and (run.data["mode"] != "loop" or run.round > 1):
        fail(f"Это текст, его читает строитель: prepare RUN {BUILDER} (stages/text.md). Codex смотрит тексты один раз, в первом круге цикла.")
    text, code = explain(limits())
    print(text, flush=True)
    if code:
        run.log(f"ревью не начато. {text}")
        sys.exit(code)
    place, task, tree, closed, _ = prepare(run, "codex", seen)
    print(f"Закрыто от проверяющего файлов: {closed}.", flush=True)
    began = time.time()
    awake()
    result, commands, trouble = codex(run, place, task)
    remove(place)
    try:
        text = show(result) if result else ""                     # before it is counted: an answer that cannot be read is not a review
    except (KeyError, TypeError, AttributeError):
        result, trouble = None, "ответ не по форме"
    if result is None:
        left, code = explain(limits())
        run.log(f"ревью круга {run.round} не состоялось: {trouble[:200]}")
        fail(f"Ревью не состоялось, это не «ошибок нет». Причина: {trouble}\n{left}", code or (4 if "usage limit" in trouble.lower() else 3))
    record(run, tree, f"{MODEL}, {EFFORT}", len(result["findings"]))
    print(f"Круг {run.round}, проверял {MODEL} ({EFFORT}): {(time.time() - began) / 60:.0f} мин, команд {commands}.\n\n{text}\n\nПолностью: {run.name}/codex-{run.round}.json")
    remind(run)


def over(run):
    return bool(run.data["rounds"]) and run.data["rounds"][-1]["verdict"] in OVER


def untold(run):
    """The full check was still going on when the last round was closed, and nobody has said yet how it has ended."""
    return bool(run.data["rounds"]) and run.data["rounds"][-1]["scenarios"] == UNTOLD


def still_open(run):
    if over(run):
        fail("Круги закончены. Новый запуск только по просьбе пользователя: start")


def counted(run):
    """The looks of this round that count, and whether two are due at once. A builder reads only the text. In the loop of a critical project a judge does not count either: he sees the reasons or the fixes."""
    data, loop = run.data, run.data["mode"] == "loop"
    counts = lambda who: data["text"] or (who in WHOLE or ", " in who if loop and data["critical"] else who != BUILDER)         # "MODEL, EFFORT" is Codex, whatever model is set now: no name of a helper has a comma
    return [r for r in data["reviews"] if r["round"] == run.round and counts(r["by"])], loop and run.round == 1 and (data["critical"] or data["text"])


def lacking(run):
    """Why this round cannot be closed yet. Nothing to say when it can."""
    mine, two = counted(run)
    others = sorted({r["by"] for r in run.data["reviews"] if r["round"] == run.round} - {r["by"] for r in mine})
    if not mine:
        return "В этом круге ещё не было ревью." + f" Не в счёт: {', '.join(others)}. Строитель читает только текст, а судья — выводы или исправления." * bool(others)
    if two and all(", " in r["by"] for r in mine):
        return f"{'Это текст: в первом круге кроме Codex его читает строитель' if run.data['text'] else 'Проект критичный: в первом круге кроме Codex смотрит и свежий Opus'}. Сначала prepare и reviewed."
    if two and not run.data["text"] and len({r["by"] for r in mine}) < 2:          # of a text one reading is enough when Codex cannot look
        return f"Проект критичный: в первом круге нужны два взгляда, а был один, {mine[0]['by']}. Сначала review, а если Codex недоступен, два отдельных Opus под именами {' и '.join(WHOLE)} (stages/1-review.md, раздел 6)."
    return ""


def stage(run):
    """The page of the skill that says what to do now. Only Claude knows whether it still sorts the findings or already repairs, and whether Codex can look at all: then more than one is named."""
    mine, two = counted(run)
    pages = ["4-finish"] if over(run) else ["3-fix"] * untold(run) + ["4-finish"] * bool(run.data["rounds"]) + ["1-review"] if lacking(run) else ["1-review"] * (two and len(mine) == 1) + ["2-triage", "3-fix"]
    page = lambda name: f"{SKILL.as_posix()}/stages/{name}.md"
    return " или ".join(map(page, pages)) + f", и ещё {page('text')}" * bool(run.data["text"]) + f", и ещё {page('eco')}" * (run.data["mode"] == "eco")


def talk():
    """The file where Claude Code keeps the conversation that runs this command. In another program there is none."""
    name = os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    with contextlib.suppress(OSError):                            # a reminder is no reason to stop a command
        for file in (Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects").glob(f"*/{name}.jsonl") if re.fullmatch(r"[\w-]+", name) else ():
            with file.open("rb"):
                return file, {"id": name, "size": file.stat().st_size}
    return None, {}


def reread(run):
    """A compaction takes away the pages of the skill that Claude has read, and half of the time it goes on without them. So every command says it until they are read again.
    Only the marks are looked for: nothing of the conversation is kept or shown."""
    file, now = talk()
    if not file:
        return
    was = run.data["talk"] or now
    lost = other = was["id"] != now["id"]
    titles = [page.read_bytes().splitlines()[0] for page in (SKILL / "stages").glob("[1-4]-*.md")]
    with file.open("rb") as conversation:
        conversation.seek(0 if other else was["size"])
        for line in conversation:
            lost = COMPACTED in line or lost and not any(title in line for title in titles)
    if not lost:
        with run.change() as data:
            data["talk"] = now
    else:                                                         # not into stdout: that is often cut with "tail"
        print(f"Эту проверку начинал другой разговор, её правил здесь нет. Прежде чем продолжать, прочитай {SKILL.as_posix()}/SKILL.md и файл своего этапа: {stage(run)}." if other else
              f"Разговор сжали, и правила этапа из него выпали. Прежде чем продолжать, прочитай заново файл своего этапа: {stage(run)}.", file=sys.stderr, flush=True)


def show(result):
    rows = []
    for n, f in enumerate(result["findings"], 1):
        conditions = "; ".join(f"{c['what']} ({'обычное' if c['usual'] else 'редкое'})" for c in f["conditions"])
        rows.append(f"## {n}. {f['title']}\n- Где: {f['file']}:{f['line']} {f['function']}\n- Что происходит: {f['happens']}\n- Должно быть: {f['expected']}\n- Условия: {conditions or 'никаких'}\n- Вред: {f['harm']}"
                    f"\n- Доказательство ({'запуском' if f['proven_by_run'] else 'по строкам'}): {f['proof']}\n- Появилась: {'в этом изменении' if f['introduced_now'] else 'была раньше'}")
    return "\n\n".join(rows or ["Находок нет."]) + f"\n\nПроверено: {'; '.join(result['checked'])}\nНе проверено: {'; '.join(result['not_checked']) or 'всё проверено'}"


# ---------------------------------------------------------------- dropped findings, causes, the decision

def whose(one):
    return "сломало исправление" if one["ours"] else "так было и до исправлений"


def answers(run, name):
    """What the judge of the fixes has written about the scenarios: for each the worst of his answers, and the other breaks beside it. What cannot be understood, or is passed over in silence, nobody has checked, and a break without a mark is taken for the worse. Nothing at all when he has written nothing."""
    file, said = run.path / "copies" / name / ANSWERS, {}
    for row in file.read_text(encoding="utf-8", errors="replace").splitlines() if file.is_file() else ():
        number, *rest = [part.strip(" \t`*") for part in row.strip(" \t|").split("|")]
        if rest and (number := re.search(r"\d+", number)):
            kind = next((kind for kind in KINDS if rest[0].lower().startswith(kind)), None)
            parts = [part.strip().lower() for part in re.split(r"[^\w\s]+", " | ".join(rest))]          # a mark is a word by itself: "редкий символ ломает вывод" is none. The first one counts: after the marks comes the story
            worse = lambda mark, milder: next((bool(re.fullmatch(mark, part)) for part in parts if re.fullmatch(f"{mark}|{milder}", part)), True)
            usual, mine = worse(r"обычн\w+( случа\w+)?", r"редк\w+( случа\w+)?"), worse(r"слома\w+( исправлени\w+)?", "(так( и)? было|не слома).*")
            said.setdefault(number[0], []).append({"kind": kind or UNKNOWN, "usual": kind == BROKEN and usual, "ours": kind == BROKEN and mine, "what": " | ".join(part for part in rest[bool(kind):] if part.lower() not in ("обычно", "редко", "сломало исправление", "так было"))})
    asked = re.findall(r"(?m)^\s*(\d+)[.)]\s", (run.path / "scenarios.md").read_text(encoding="utf-8")) if said else []
    silent = [{"kind": UNKNOWN, "usual": False, "ours": False, "what": "судья не ответил"}]
    ranked = {n: sorted(said.get(n, silent), key=lambda one: (KINDS.index(one["kind"]), not one["usual"], not one["ours"])) for n in sorted({*asked, *said}, key=int)}
    return {n: {**worst, "what": worst["what"] + "".join(f"; ещё {'обычно' if one['usual'] else 'редко'}, {whose(one)}: {one['what']}" for one in rest if one["kind"] == BROKEN)} for n, (worst, *rest) in ranked.items()}


def heard(run, news):
    """What the judge has said about the code as it is now. Once it has changed, his answers say nothing about it."""
    return next((look["answers"] for look, fresh in reversed([*zip(run.data["reviews"], news[1:])]) if look.get("answers") and not fresh), {})


def failing(data, said, ours=False):
    """Scenarios that fail in a case that is not rare, and nobody has written down why they stay so. With "ours" only those that a fix has broken."""
    return {n: one for n, one in said.items() if one["usual"] and (one["ours"] or not ours) and n not in data["left"]}


def spell(said, left=()):
    """The same in words, for the log and for the report: first what matters."""
    of = lambda kind, usual=False: [n for n, one in said.items() if (one["kind"], one["usual"]) == (kind, usual)]
    return "; ".join([f"проходят {', '.join(of(PASSES))}"] * bool(of(PASSES)) + [f"нарушен {n}, {whose(said[n])}: {said[n]['what']}" + (f". Оставлен: {left[n]}" if n in left else "") for n in of(BROKEN, True)]
                     + [f"{n} проходит, кроме редкого случая, {whose(said[n])}: {said[n]['what']}" for n in of(BROKEN)] + [f"не проверен {n}: {said[n]['what']}" for n in of(UNKNOWN)])


def record(run, tree, who, findings, said=()):
    with run.change() as data:
        if not over(run) and all(r["round"] != run.round for r in data["reviews"]):         # a new round makes everything dropped before it one round older
            items = [{**i, "left": i["left"] - 1} for i in read(run.project / "rejected.json")]
            write(run.project / "rejected.json", [i for i in items if i["left"] >= 0])
            data["tried"], data["attempts"] = empty()["tried"], 0
        data["reviews"].append({"round": run.round, "tree": tree, "by": who, "findings": findings, "exact": data["exact"] if data["snap"] == tree else "", **({"answers": said} if said else {})})
        data["prepared"].pop(who, None)                           # the copy goes, and the same answer is not counted twice
        data["left"] = {} if said else data["left"]               # the reasons were about his former answers
    run.log(f"{'последний взгляд' if over(run) else f'круг {run.round}'}, проверял {who}: находок {findings}" + (f". Сценарии: {spell(said)}" if said else ""))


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


def decide(data, fixed, passed, total, grown, seen=True, fresh=()):
    """What next, from the numbers alone: this is a rule, not an opinion."""
    number, loop = len(data["rounds"]) + 1, data["mode"] == "loop"
    places = [p for r in data["rounds"] for p in r["fixed"]] + fixed
    often = sorted({p for p in places if places.count(p) >= SAME_PLACE})
    if passed < total and data["attempts"] < ATTEMPTS:
        return "ЧИНИТЬ", f"не проходят сценарии: {total - passed} из {total}. Это такая же находка: найди причину (этап 2), исправь (этап 3) и закрой круг снова"
    if passed < total:
        return "СТОП", f"сценарии не проходят и после {ATTEMPTS} попыток: {total - passed} из {total}"
    if not fixed and fresh:                                       # small edits of a text, or tests: no reason for another round, but somebody has to see them
        return LAST, f"существенного больше нет, но этих правок никто, кроме тебя, не видел: {brief(fresh)}. {SHOW}"
    if not fixed:
        return "ГОТОВО", "все сценарии проходят, чинить больше нечего. Код больше не меняй"
    if loop and often:
        return "СТОП", f"в третий раз чинится одно и то же место: {', '.join(often)}"
    if loop and grown > GROWTH_FROM and grown > data["size"]:
        return "СТОП", f"исправления добавили {grown} строк, а вся задача {data['size']}"
    if loop and number >= ROUNDS:
        return "СТОП", f"прошло кругов: {number}, а чинить всё ещё есть что"
    if not seen:
        return "ГОТОВО", "все сценарии проходят, но исправления лежат только в файлах, закрытых от проверяющего. Их никто не смотрел, скажи об этом в отчёте. Код больше не меняй"
    if loop:
        return "ЕЩЁ КРУГ", "исправления ещё никто не видел: " + (f"prepare RUN {BUILDER}" if data.get("text") else "review")
    if number == 1:
        return "ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ", "их ещё никто не видел. " + ("Смотрит ещё один свежий Sonnet: prepare, потом reviewed" if data["mode"] == "eco" else
                                                                       "Путь короткий, смотрит Codex: review" if data["short"] else "Смотрит второй судья: prepare, потом reviewed")
    return LAST, f"кругов больше нет, а последних исправлений ещё никто не видел. {SHOW}"


def ours(data, name, fixed=()):
    """What had been changed outside of --paths before the run began belongs to somebody else, unless a fix has gone there."""
    return name not in data["others"] or name in {place.split("::")[0] for place in (*fixed, *(p for r in data["rounds"] for p in r["fixed"]))}


def changed(run, now, end=False):
    """For the code before the change and for every look: what a reviewer would see now and that state did not have. Documents count where a builder reads them, and at the end only those that were checked: an old mistake may be written down in the others."""
    data = run.data
    if not data["reviews"]:
        return [[]]
    trees = [data["before"], *(r["tree"] for r in data["reviews"]), data["tried"]["tree"] or data["reviews"][-1]["tree"], now]         # the last but one is what the last round was closed with
    opened = dict(zip(dict.fromkeys(trees), run.shadow.open(*dict.fromkeys(trees))))
    *seen, closed, state = (run.shadow.rows(opened[tree]) for tree in trees)
    prose = data["text"] or any(r["by"] == BUILDER for r in data["reviews"])
    checked = lambda n: any(rows.get(n) != seen[0].get(n) for rows in (*seen[1:], closed))
    late = lambda n: checked(n) or not end
    counts = lambda n: prose and late(n) if TEXTS.search(n) else ours(data, n) or PAPERS.search(n) and late(n)          # documents and tests are not named in --fixed, so nobody can tell whose edit it was
    return [[n for n in sorted({**rows, **state}) if rows.get(n) != state.get(n) and counts(n)] for rows in seen]


def unlooked(news):
    """What only its author has seen."""
    return news[-1] if all(news) else []                          # half of one state and half of another is a new one


def close(run, given):
    later = given.scenarios == LATER
    found = re.fullmatch(r"(\d+)/(\d+)", "1/1" if later else given.scenarios)
    if not found or not 0 <= int(found[1]) <= int(found[2]) or not int(found[2]):
        fail("Сценарии укажи так: --scenarios ПРОШЛО/ВСЕГО, например 5/5")
    still_open(run)
    with run.change() as data:
        root, now = Path(data["root"]), run.shadow.take()
        reviews = lambda: [r for r in data["reviews"] if r["round"] == run.round]
        looked = lambda tree: len(set(run.shadow.open(tree, now))) == 1        # has a reviewer seen all that may be seen
        if data["rounds"] and not reviews():                      # nothing to look at in this round: then the one before it goes on
            data["rounds"].pop()
            if not looked(reviews()[0]["tree"]):
                fail("В этом круге ещё не было ревью.")
        if trouble := lacking(run):
            fail(trouble)
        number, mine = run.round, counted(run)[0]
        were = run.shadow.files(mine[0]["tree"])
        given.fixed = ["::".join([inside(root, place.split("::")[0], were), *place.split("::")[1:]]) for place in given.fixed]
        if not data["git"]:                                       # not named before the fix: from now on it is seen
            now, _ = widen(run, data, sorted({n for n in (place.split("::")[0] for place in given.fixed) if (root / n).is_file()}))
        grown = run.shadow.lines(data["first"], now)
        since, differs = data["tried"]["tree"] or mine[0]["tree"], set(run.shadow.names(mine[0]["tree"], now))
        same = {*were, *run.shadow.files(since)} - differs - {*run.shadow.still}          # as they were reviewed: what was tried in these has been taken back
        named, before = ([place for place in places if place.split("::")[0] not in same] for places in (given.fixed, data["tried"]["fixed"]))
        fixed, touched = before + named, [n for n in run.shadow.names(since, now) if n in differs and not PAPERS.search(n)]
        if touched and not named:
            fail(f"Код изменился ({brief(touched)}), а {'в --fixed этого нет' if given.fixed else '--fixed пуст'}. Назови исправленные места или верни код как был.")
        text = data["text"] and all(TEXTS.search(n) or not ours(data, n, fixed) for n in run.shadow.visible(sorted(differs)))          # a text has led to a fix in the code: from the next look on it is code
        news, total = changed(run, now), int(found[2])
        said = heard(run, news)
        broken, unsure = failing(data, said), [n for n, one in said.items() if one["kind"] == UNKNOWN]
        passed = max(min(int(found[1]), total - len(broken)), 0)
        last = next((look["tree"] for look in reversed(mine[1:]) if data["mode"] != "loop" and called(look["by"]) == "fixes"), "")          # in the one-off form a new judge may have looked after the former
        late = {*run.shadow.names(last, now), *run.shadow.still} if last else {place.split("::")[0] for place in fixed}          # and then only what was fixed after him needs one more look
        verdict, why = decide({**data, "text": text}, [place for place in fixed if place.split("::")[0] in late], passed, total, grown, not looked(last or reviews()[0]["tree"]), unlooked(news))
        if later and (verdict != "ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ" or data["attempts"]):
            fail(f"«{LATER}» годится один раз: в одноразовой форме, когда первые исправления ещё покажут. Здесь дождись конца полной проверки и назови числа: --scenarios 5/5")
        told = UNTOLD if later else f"{passed}/{total}"
        why += f". Второй судья: {spell(broken)}. Он неправ, или так было и до задачи — запиши почему и закрой круг снова: {LEAVE}" * bool(broken) + f". Из них судья не проверил {', '.join(unsure)}: засчитано только с твоих слов" * bool(unsure)
        data["tried"] = {"fixed": fixed, "tree": now}
        if verdict == "ЧИНИТЬ":
            data["attempts"] += 1
        else:
            data["rounds"].append({"fixed": fixed, "scenarios": told, "verdict": verdict})
            data["text"] = text
            data["prepared"] = {}                                 # a copy of this round is no review of the next one
        fresh, keyed = unseen(run, now) if verdict not in ("ЧИНИТЬ", "ГОТОВО") else ("", [])
        data.update({"shown": now, "keyed": keyed} if fresh else {})      # told below, before the next review
    run.log(f"круг {number}: сценарии {told}, исправлено: {', '.join(given.fixed) or 'ничего'}. {verdict}: {why}")
    print(f"{verdict}: {why}.\nИсправления добавили {grown} строк кода, вся задача {data['size']}.")
    if fresh:
        print(f"{fresh} Посмотри, нет ли там личного. Лишнее закрой: --hide ШАБЛОН")


def widen(run, data, names):
    """Without git only named files are known. New ones are known from now on, and what is in them already is not our growth. With git everything is known anyway."""
    new = [n for n in names if not within(n, [s.removeprefix(":(literal)") for s in data["scope"]])]
    data["scope"] += [":(literal)" + n for n in new]
    now = run.shadow.take()
    data["first"] = run.shadow.mix(data["first"], now, new)
    return now, new


def snap(run, names):
    with run.change() as data:
        root = Path(data["root"])
        names = [inside(root, n) for n in names]
        if not data["git"] and any((root / n).is_dir() for n in names):
            fail("Назови файлы по именам: папку без git целиком показывать нельзя.")
        data["snap"], new = widen(run, data, names)
        data["exact"] = run.shadow.exact(data["snap"])
        run.shadow.study(data["snap"])
        for review in data["reviews"] if new else []:             # they were there before the fix: the next reviewer has to see only the fix
            review["tree"] = run.shadow.mix(review["tree"], data["snap"], new)
    print("Запомнено. Вернуть файл: undo")


def undo(run, names):
    """Nothing is deleted: whatever lies in the place of a file now is put aside, then the file comes back from the snapshot."""
    with run.change() as data:
        root, was = Path(data["root"]), set(run.shadow.files(data["snap"]))
        names, now = [inside(root, n, was) for n in names], set(run.shadow.files(run.shadow.take()))
        strange = [n for n in names if n in run.shadow.still or n not in was and (n not in now or not data["git"])]
        if strange:                                               # without git nobody can tell whether the file is new; of a marked one only the version from git is known
            fail(f"Этих файлов снимок не знает, верни их сам: {', '.join(strange)}")
        aside = run.path / "undone" / f"{datetime.datetime.now():%H%M%S-%f}"
        for name in sorted(names):                                # first everything goes aside, folders before what lies in them, then everything comes back
            for part in [*reversed(Path(name).parents)][1:] + [Path(name)]:                   # a folder on the way may have become a file or a link
                if os.path.lexists(root / part) and (part == Path(name) or linked(root / part) or not (root / part).is_dir()):
                    (aside / part).parent.mkdir(parents=True, exist_ok=True)
                    if linked(root / part):                       # only the link: what it leads to stays where it is
                        lead(root / part, aside / part)
                        os.unlink(root / part)
                    else:
                        shutil.move(root / part, aside / part)
        exact = run.shadow.rows(data["exact"]) if data["exact"] else ()          # a run of a former version has none, and without git a file may have been named only later
        for name in names:
            if name in was:
                run.shadow.lay(name, data["exact"] if name in exact else data["snap"])
    back, new = ([n for n in names if (n in was) == known] for known in (True, False))
    said = "; ".join([f"возвращено как было: {', '.join(back)}"] * bool(back) + [f"убрано, до исправления этого не было: {', '.join(new)}"] * bool(new))
    run.log(said)
    print(f"{said[0].upper()}{said[1:]}. То, что лежало на их месте: {aside.as_posix()}")


def attempt(run, command):
    """A new test may delete or overwrite something real: it is only as careful as its author. Here it writes into the project and into temporary folders, and reaches neither the network nor the programs that are running."""
    if not command:
        fail("Назови команду: try RUN КОМАНДА")
    shell = [] if len(command) > 1 else ["cmd", "/d", "/c"] if WINDOWS else ["sh", "-c"]          # one line in quotes: "a && b"
    try:
        code = subprocess.run([*program(), "sandbox", "-P", ":workspace", *(("-c", 'windows.sandbox="mxc"') if WINDOWS else ()), "-C", run.data["root"], "--", *shell, *command], stdin=subprocess.DEVNULL).returncode
    except OSError as error:
        fail(f"Песочница Codex не запускается: {error}. Посмотри сам, что тест удаляет и пишет за пределами проекта, и запусти его как обычно.")
    print(f"Песочница, код {code}. " + ("Прочитай вывод. Тест упал на своей проверке — так и надо, пока поломка не исправлена. Упал на удалении или записи за пределами проекта — подмени в тесте настоящую папку, базу или службу. "
          "Ему нужны сеть, свой сервер, .git или домашняя папка — посмотри, куда ведут его удаления и записи, и запусти как обычно. Команда не запустилась — поправь её, составную дай одной строкой в кавычках." if code else
          "Ошибку, которую код сам глотает, она не показывает. До первого обычного запуска посмотри, куда ведут удаления и записи теста и кода под ним: настоящую папку, базу или службу подмени в тесте."), file=sys.stderr, flush=True)
    sys.exit(code)


def finish(run, why):
    first = run.shadow.git.exists()                               # the second time all that there was to say is in the log
    news = changed(run, run.shadow.take(), end=True) if first and Path(run.data["root"]).is_dir() else [[]]
    fresh, said = unlooked(news), heard(run, news)
    spoilt, looks = failing(run.data, said, ours=True), sum(r["round"] == run.round for r in run.data["reviews"])
    if spoilt and over(run) and looks <= ATTEMPTS and not why:
        fail(f"Запуск не закончен: {spell(spoilt)}. {BACK}")
    if first and untold(run) and not why:
        fail("Запуск не закончен: чем кончилась полная проверка, не сказано. Закрой круг с её числами: close RUN --scenarios 5/5, исправлял — ещё и --fixed")
    if fresh and not why:
        fail(f"Запуск не закончен: этого никто, кроме тебя, не видел: {brief(fresh)}. Верни код, каким его смотрели, или покажи второму судье (stages/4-finish.md, «Последний взгляд»). "
             "Правка чужая или закончить велел пользователь — назови причину: finish --unseen ПОЧЕМУ, и скажи об этом в отчёте.")
    sweep(run.path)
    count = f"Сценарии для отчёта, по ответу второго судьи: {spell(said, run.data['left'])}" if said else f"Сценарии для отчёта: {run.data['rounds'][-1]['scenarios']}" + ", и кроме тебя их никто не проходил" * (not run.data["text"]) if first and run.data["rounds"] else ""
    run.log("запуск закончен" + (f". Никто не видел: {brief(fresh)}. Причина: {why}" if fresh else "") + f". {count}" * bool(count))
    print(f"Копии и пробные файлы удалены. Журнал: {run.name}/log.md" + (f"\nФайлы, убранные откатом, остались: {run.name}/undone" if (run.path / "undone").exists() else ""))
    if count:
        print(count)
    for reason in run.data["bare"]:
        print(f"Помощники работали без ограды, скажи об этом в отчёте: {reason}")


def status(run):
    data = run.data
    print(f"{FORMS[data['mode']]}, путь {route(data)}{', проект критичный' if data['critical'] else ''}. Проект: {data['root']}")
    looks = sum(r["round"] == run.round for r in data["reviews"])
    print((f"Круги закончены: {data['rounds'][-1]['verdict']}. Взглядов после этого: {looks}." if over(run) else f"Открыт круг {run.round}, ревью в нём: {looks}.") + f" Что делать сейчас: {stage(run)}\n\n{(run.path / 'log.md').read_text(encoding='utf-8')}")
    print(f"--- профиль проекта\n{profile(Path(data['root']), run.project)}\n")
    for name in ("request.md", "scenarios.md"):
        if (run.path / name).exists():
            print(f"--- {name}\n{(run.path / name).read_text(encoding='utf-8').strip()}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    p = commands.add_parser("start")
    form = p.add_mutually_exclusive_group()
    form.add_argument("--loop", action="store_true")
    form.add_argument("--eco", action="store_true")
    p.add_argument("--base")
    p.add_argument("--paths", nargs="+", action="extend")
    p.add_argument("--files", nargs="+", action="extend")
    p.add_argument("--open", nargs="+", action="extend")
    p.add_argument("--hide", nargs="+", action="extend", default=[])
    p = {name: commands.add_parser(name) for name in ("review", "prepare", "reviewed", "snap", "undo", "try", "reject", "cause", "diff", "close", "status", "finish")}
    for one in p.values():
        one.add_argument("run")
    for name in ("prepare", "reviewed"):
        p[name].add_argument("name")
    for name in ("review", "prepare"):
        p[name].add_argument("--hide", nargs="+", action="extend", default=[])
        p[name].add_argument("--seen", action="store_true")
    p["prepare"].add_argument("--urgent", default="")
    p["prepare"].add_argument("--bare", default="")
    p["finish"].add_argument("--unseen", default="")
    p["reviewed"].add_argument("--findings", type=int, required=True)
    p["diff"].add_argument("--steps", action="store_true")
    p["snap"].add_argument("file", nargs="*")
    p["undo"].add_argument("file", nargs="+")
    p["try"].add_argument("words", nargs=argparse.REMAINDER)
    for name, wanted in (("reject", ("place", "what", "why")), ("cause", ("place", "what"))):
        for word in wanted:
            p[name].add_argument("--" + word, required=True)
    p["close"].add_argument("--scenarios", required=True)
    p["close"].add_argument("--fixed", nargs="+", action="extend", default=[])
    commands.add_parser("limits").add_argument("--wait", action="store_true")
    given = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="surrogateescape")       # names and code that are not UTF-8 are printed as they are
    for name in out("git", "rev-parse", "--local-env-vars").split():
        os.environ.pop(name, None)                                # inside a git hook these point into the project's own .git

    if given.command == "start":
        return start(given)
    if given.command == "limits":
        if given.wait:
            wait()
        text, code = explain(limits())
        print(text)
        sys.exit(code)
    run = Run(given.run)
    reread(run)
    if getattr(given, "hide", None):
        with run.change() as data:
            data["hide"] += [p for p in map(plain, given.hide) if p]
    if given.command == "review":
        review(run, given.seen)
    elif given.command == "prepare":
        if given.name == "codex":
            fail("Имя codex занято: в этой копии работает сам Codex.")
        place, _, _, closed, why = prepare(run, given.name, given.seen, given.urgent, given.bare)
        print(f"Копия: {place.as_posix()}\nЗадание: {run.name}/task-{given.name}.md\nЗакрыто файлов: {closed}\nПомощник: агент типа " + (f"general-purpose, без ограды: {why}" if why else f"{HELPER}, его команды пишут только в копию"))
    elif given.command == "reviewed":
        if given.name not in run.data["prepared"]:
            fail(f"Копии «{given.name}» в этом круге не было: сначала prepare.")
        said = answers(run, given.name) if called(given.name) == "fixes" else {}
        record(run, run.data["prepared"][given.name], given.name, given.findings, said)
        clear(run.path / "copies" / given.name)
        if said:
            print(f"Сценарии: {spell(said)}.")
        if over(run):
            looks, spoilt = [r for r in run.data["reviews"] if r["round"] == run.round], failing(run.data, said, ours=True)
            usual = [{n for n, one in look.get("answers", {}).items() if one["usual"]} for look in looks]
            worse = len(looks) > 1 and failing({"left": {}}, looks[-2].get("answers", {}), ours=True) and (len(usual[-1]) > len(usual[-2]) or {*spoilt} - usual[-2])
            back = changed(run, looks[-1]["tree"], end=True)[-2] if worse else []
            names = [n for n in run.shadow.names(looks[-2]["tree"], looks[-1]["tree"]) if n in back or ours(run.data, n) and not TEXTS.search(n)] if worse else []          # code that no reviewer is shown goes back as well
            if names:
                with run.change() as data:                        # whichever of the two states stays, nothing more is asked about it
                    data.update(snap=looks[-2]["tree"], exact=looks[-2].get("exact", ""))
                    data["left"].update(dict.fromkeys(usual[-1] | usual[-2], "после срочной правки сломанного стало больше, дальше не чинили"))
                print(f"Стало хуже. Снимал исправление — верни код, каким его видел прошлый взгляд: undo RUN {' '.join(map(shlex.quote, names))}, чужие файлы из команды убери. Закрывал утечку или потерю данных — оставь как есть. Потом заканчивай, а что осталось сломанным, назови в отчёте.")
            elif spoilt and len(looks) <= ATTEMPTS:
                print(f"Исправление сломало сценарий {', '.join(spoilt)}. {BACK}.")
            print("Это был последний взгляд. Остальной код больше не меняй: что стоит чинить, назови в отчёте с советом. Утечка или потеря данных — исправь и покажи ещё раз: prepare --urgent ЧТО.")
        remind(run)
    elif given.command == "snap":
        snap(run, given.file)
    elif given.command == "undo":
        undo(run, given.file)
    elif given.command == "try":
        attempt(run, given.words[given.words[:1] == ["--"]:])
    elif given.command == "reject" and re.match(r"\s*сценари[йи]\b", given.place, re.I):
        numbers = re.findall(r"\d+", given.place) if re.fullmatch(r"\s*сценари[йи]\s[\s\d,и]+", given.place, re.I) else []          # a guess could excuse another scenario
        if not numbers:
            fail("Назови только номера: --place \"сценарий 2\" или \"сценарии 1, 3\". Остальное пиши в --what")
        with run.change() as data:
            data["left"].update(dict.fromkeys(numbers, given.why))
        run.log(f"сценарий {', '.join(numbers)} остаётся как есть: {given.what}. Причина: {given.why}")
    elif given.command == "reject":
        remember(run, "rejected.json", {"place": given.place, "what": given.what, "why": given.why, "left": REJECT_ROUNDS})
        run.log(f"отброшено: {given.place}: {given.what}. Причина: {given.why}")
    elif given.command == "cause":
        remember(run, "causes.json", {"place": given.place, "what": given.what, "date": f"{datetime.date.today():%d.%m.%Y}", "run": run.path.name})
        run.log(f"причина: {given.place}: {given.what}")
    elif given.command == "diff":
        was = run.data["first"]
        for tree, who in [(r["tree"], r["by"]) for r in run.data["reviews"] if given.steps] + [(run.shadow.take(), "ещё никто")]:
            if tree != was:
                print(f"=== это смотрел: {who} ===\n" * given.steps + run.shadow.diff(was, tree))
            was = tree
    elif given.command == "close":
        close(run, given)
    elif given.command == "status":
        status(run)
    elif given.command == "finish":
        finish(run, given.unseen)


if __name__ == "__main__":
    main()
