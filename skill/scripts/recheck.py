#!/usr/bin/env python3
"""Helper of the recheck skill: snapshots, the closed copy for the reviewer, the Codex run, limits, the decision of the loop.

  recheck.py start [--loop] [--base REF] [--paths P...] [--files F...] [--hide GLOB...]
  recheck.py review RUN [--hide GLOB...] [--seen]     copy the project, run Codex on it, print the findings
  recheck.py prepare RUN NAME [--hide GLOB...] [--seen]     only the copy and the task text, for a reviewer or a judge that is not Codex
  recheck.py reviewed RUN NAME --findings N           that reviewer has finished: count it as a review of this round
  recheck.py snap RUN [FILE...]    remember the code before a fix; without git name the files that are about to change
  recheck.py undo RUN FILE...      put these files back as they were at the last snap; what lay there before stays in RUN/undone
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
import string
import subprocess
import sys
import time
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("RECHECK_STATE") or Path.home() / ".local/state/recheck")
CODEX = os.environ.get("RECHECK_CODEX", "codex")
MODEL, EFFORT = os.environ.get("RECHECK_MODEL", "gpt-6.3-astra"), os.environ.get("RECHECK_EFFORT", "high")
TITLE = "Профиль для ревью"                       # the section where a project tells about itself
HEADING = r"#+[ \t]+[*_]*(?:{})[ \t:*_#]*"

ROUNDS = 3               # the loop stops after this many rounds,
SAME_PLACE = 3           # at this fix of one and the same place,
GROWTH_FROM = 100        # or when the fixes are longer than the task; below this many lines they are not compared
SMALL = 100              # lines of code: up to here a change goes the short way, if nothing delicate is touched
ATTEMPTS = 2             # how many times a round may be sent back because a scenario fails
REJECT_ROUNDS = 3        # for how many rounds a dropped finding is remembered
WEEK_LOW = 90            # per cent of the week used: time to warn
MINUTES = 90             # a review that takes longer is broken
COPY_LIMIT_MB = 2000     # more dependencies than this are not copied
BIG = 1_000_000          # bytes: a file outside git that is larger is a dump, not code

# Never reaches the reviewer, whether git tracks it or not: keys, passwords and anything that is already signed in somewhere.
SECRET = re.compile(r"""
      \.env(rc|[-_.].*)? | .*\.env | \.dev\.vars.* | \.?secrets?([-_.].*)?\.(json|ya?ml|toml|ini|txt) | \.secrets?
    | .*credentials(.*\.(json|ya?ml|toml|ini|txt|csv|xml))? | .*passwords?\.(txt|csv|json) | \.?vault[-_]pass.*
    | auth\.json | token\.(json|pickle) | client_secret.*\.json | .*service.*account.*\.json | .*firebase-adminsdk.*\.json | .*[-_]key\.json | local\.settings\.json | wp-config\.php
    | .*\.(pem|key|p8|p12|pfx|jks|keystore|keytab|ppk|ovpn|kdbx) | id_(rsa|dsa|ecdsa|ed25519).*
    | [._]netrc | \.(npmrc|pypirc|pgpass|my\.cnf|htpasswd|git-credentials|s3cfg|boto) | rclone\.conf | kubeconfig.* | .*\.kubeconfig | .*\.tfvars(\.json)? | .*\.tfstate(\..*)?
    | .*\.har | .*storage.*state.*\.json | cookies.*\.(json|txt) | logins(-backup)?\.json | signedinuser\.json | local\ state
    | ((.*\ )?(cookies(\.binarycookies)?|(login|web)\ data(\ for\ account)?) | .*\.(session|db3?|sqlite3?))(-(wal|shm|journal))?
    """, re.X | re.I)
SECRET_PLACE = re.compile(r"(^|/)(\.(aws|ssh|gnupg|kube|azure|gcloud|secrets?|envs?|auth)/|\.docker/config\.json$"
                          r"|secrets?/(?!.*\.(py|[jt]sx?|mjs|go|java|kt|rb|php|rs|cs|swift|cpp|c|h|sh|sql|md)$))", re.I)
SECRET_OK = re.compile(r"\.env\.(example|sample)", re.I)
SPARE = re.compile(r"(\.(bak|backup|old|orig|save|swp|gz|bz2|xz|zst|zip|\d+)|~)+\Z", re.I)      # server.key.bak is closed as well as server.key
# How the author came to the solution: the reviewer judges the code, not the reasons.
REASONS = ["docs/records", "docs/records.md", "docs/plan.md", "docs/decisions*", "docs/adr", "DECISIONS*.md", "PLAN*.md", ".claude/plans", "CLAUDE.local.md"]
# Outside git these kinds are somebody's pictures and papers. So is everything that is not a text, see "private".
PERSONAL = set("jpg jpeg png heic heif avif webp gif bmp tif tiff psd pdf epub mp3 ogg wav m4a mp4 mov avi mkv webm xls xlsx xlsm xlsb ods csv tsv doc docx odt rtf pages numbers ppt pptx odp"
               " eml mbox mht mhtml vcf ics zip gz tgz tar bz2 xz zst 7z rar dump bak log".split())
HEAVY = ["node_modules", ".venv", "venv"]         # dependencies; "vendor" too, when a package manager has made it
VENDOR = ["autoload.php", "composer", "modules.txt", "bundle"]
PAPERS = re.compile(r"(^|/)(tests?|__tests__|spec|fixtures?|e2e)(/|$)|(\.|_|-)(test|spec)\.\w+$|(^|/)test_[^/]+$|\.(md|snap|svg)$")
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


def remove(path):
    """A reviewer may have left folders nobody can write to: they have to go as well."""
    subprocess.run(["chmod", "-R", "u+rwX", str(path)], capture_output=True)
    shutil.rmtree(path, ignore_errors=True)


def inside(root, name, known=()):
    """A name relative to the project. From the current folder, if there is or was such a file, otherwise from the root: that is how we print names."""
    here = Path.cwd() if root in (Path.cwd(), *Path.cwd().parents) else root
    near, far = (os.path.relpath(folder / name, root) for folder in (here, root))
    return far if there(root, far, known) and not there(root, near, known) else near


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
    return f"{brief(names)} (все имена: {path})"


# ---------------------------------------------------------------- keys inside the files

def listing(text):
    return "|".join(re.sub("#.*", "", text).split())


# How a key begins. Both git grep -E and Python read these lists. No ordinary word begins like this:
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
NAME = "|".join("".join(f"[{c.upper()}{c}]" if c.isalpha() else c for c in word) for word in ("key", "token", "secret", "pass", "pwd", "cred", "api_?hash", "string_?session", "session_?string"))
FIELD = f"(?:{NAME})(?![Ii][SsZz])(?:[A-Za-z0-9_]|-(?=[A-Za-z0-9])){{0,40}}" + r"""(?:["'`]?(?:[][ .&<>*|?!=():\t][][A-Za-z0-9_ .&<>*|?!=():\t]{0,60})?(?:=>?|<-|[|][|]|[?][?:]| or|:|[(]) *["'`]|["'`][)]?, *["'`\\]{1,3}| *[{] *get;[^=]{1,30}= *["'`]|[]["'`=:>(){}|?*\\ \t]{1,60})"""
AUTH = r"""(?:[Bb](?:earer|asic)|[Aa]uthorization["': ]+[A-Za-z-]+) """
# git finds the lines where a key may stand, Python decides. With ".*" git would take a minute for a JSON file in one line
HINT = f"(^|[^A-Za-z0-9]|{BORDER})(({SURE}|{WORDY}){BODY}|{'|'.join(a + b for a, b in EXACT.items())})|({NAME}|[Bb]earer|[Bb]asic|[Aa]uthorization).{{0,120}}({BODY}|{MIXED})" + r"""|://[^][ "'`<>/:@?#]*:[^][ "'`<>/@]{6,}@"""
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


class Keys:
    """Keys and passwords that stand right in the code. The file stays in sight, only the key is covered, and in every other place where it stands as well."""

    def __init__(self):
        self.found = {}                                           # key: its turn and its number

    def learn(self, text):
        for pattern in (PEM, KEY, COUNTED, CALLED, ADDRESS):
            for key in (key for m in pattern.finditer(text) for key in keys_in(m)):
                self.found.setdefault(key, (pattern in (CALLED, ADDRESS), -len(key), len(self.found) + 1))

    def cover(self, text):
        for key in sorted(self.found, key=self.found.get):        # first those with a beginning that tells whose key it is, that stays; then the longest: one password may be the beginning of another
            text = text.replace(key, zeros(key, self.found[key][2]))
        return PEM.sub(ending, text)


# ---------------------------------------------------------------- snapshots of the code

GONE = f"0 {'0' * 40}\t"                          # with a name after it: this file is not there


class Shadow:
    """Keeps every state of the code in a git repository of its own. The .git of the project is only read."""

    def __init__(self, run):
        self.run, self.root, self.git, self.keys, self.studied = run, Path(run.data["root"]), run.path / "shadow.git", Keys(), []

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
            (self.git / "objects/info/alternates").write_text(f"{objects}\n")
            ignore += own.read_text(errors="replace").splitlines() if own.exists() else []
        (self.git / "info/exclude").write_text("\n".join(ignore) + "\n")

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

    def visible(self, names):
        """Of these files the ones a reviewer may see. What is encrypted in git lies open on the disk: once closed, it is closed to the end of the run."""
        ask, data = ("check-attr", "-z", "--stdin", "filter"), "".join(n + "\0" for n in names)
        rules = (out("git", *ask, cwd=self.root, data=data) if self.run.data["git"] else self.call(*ask, data=data)).split("\0")       # only the project's own git knows all its rules
        coded = {*self.run.data["coded"], *(n for n, rule in zip(rules[::3], rules[2::3]) if re.search("crypt|sops|secret|vault|openssl|gpg", rule))}
        self.run.data["coded"] = sorted(coded)
        return [n for n in names if n not in coded and not hidden(n, self.run.data["hide"])]

    def files(self, tree):
        return [n for n in self.call("ls-tree", "-r", "--name-only", "-z", tree).split("\0") if n]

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
        """Every file of this state: its mode, type and id."""
        return {row.split("\t", 1)[1]: row.split("\t", 1)[0].split() for row in self.call("ls-tree", "-r", "-z", tree).split("\0") if row}

    def text(self, blob):
        return out("git", "--git-dir", str(self.git), "cat-file", "blob", blob)

    def search(self, tree, *what, among=(), data=None):
        return self.call("grep", "-a", "--no-color", "--no-recurse-submodules", *what, tree, "--", *(among if len(among) < 2000 else ()), data=data, nothing=1, fault="Поиск ключей в коде не получился")

    def study(self, *trees):
        """Learns the keys of the request, of these states and of all that this run has seen before: a key that had its name in the first round may stand without it in the third."""
        data, request = self.run.data, self.run.path / "request.md"
        self.keys.learn(data["where"] + "\n" + (request.read_text(encoding="utf-8") if request.exists() else ""))
        data["studied"] = [t for t in dict.fromkeys([*data["studied"], data.get("before"), data.get("first"), *trees]) if t]
        for tree in data["studied"]:
            if tree not in self.studied:
                among = [":(literal)" + n for n in self.names(self.studied[-1], tree)] if self.studied else []         # of every further state only what is new in it
                self.studied.append(tree)
                armored = [n.split(":", 1)[1] for n in self.search(tree, "-l", "-z", "-F", "-e", "PRIVATE KEY", among=among).split("\0") if n]
                rows = self.rows(tree) if armored else {}
                for part in (self.search(tree, "-h", "-E", "-e", HINT, among=among), *(self.text(rows[n][2]) for n in armored)):
                    self.keys.learn(part)

    def keyed(self, *trees):
        """Files of these states, open to a reviewer, that have keys inside."""
        self.study(*trees)
        known = "\n".join(self.keys.found)
        return {n for tree in trees if known for n in self.visible([n.split(":", 1)[1] for n in self.search(tree, "-l", "-z", "-F", "-f", "-", data=known).split("\0") if n])}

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
                told = name.rsplit("/", 1)[-1] in ("AGENTS.md", "CLAUDE.md")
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


def hidden(name, extra=()):
    return secret(name) or any(covers(p, name, exact=True) for p in REASONS) or any(covers(p, name) for p in extra)


def covers(pattern, name, exact=False):
    """"samples" and "samples/*" mean everything below, at any depth; each "**/" may also mean no folder at all.
    "*.sql" closes DUMP.SQL as well, but our own PLAN*.md is not a page about a plan: with "exact" the case of letters counts."""
    first, *rest = re.split(r"(?<![^/])\*\*/", pattern)
    ways = [first]
    for part in rest:
        ways = [way + gap + part for way in ways for gap in ("", "*/")]
    same = str if exact else str.lower
    return any(fnmatch.fnmatchcase(same(f"/{name}"), same(f"*/{way}{end}")) for way in ways for end in ("", "/*"))


def plain(pattern):
    return re.sub(r"/\*\*$", "", pattern.strip(" `").removeprefix("./")).strip("/")


# ---------------------------------------------------------------- a run and its memory

def empty():
    """What a run begins with. One that a former version has begun may lack some of it, and an update must not break it: it acts at once in all sessions."""
    return {"paths": [], "reviews": [], "rounds": [], "attempts": 0, "tried": {"fixed": [], "tree": ""}, "prepared": {}, "coded": [], "shown": "", "asked": "", "keyed": [], "named": [], "studied": []}


class Run:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        if not (self.path / "run.json").exists():
            fail(f"Нет такого запуска: {path}. Начни с «recheck.py start».")
        self.data = {**empty(), **read(self.path / "run.json")}
        self.shadow = Shadow(self)

    @contextlib.contextmanager
    def change(self):
        """One writer at a time: in the first round of a critical project two reviewers work side by side."""
        with (self.project / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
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
    files, paths = ([inside(root, n, were) for n in names or []] for names in (given.files, given.paths))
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
             f"в {root}/AGENTS.md, а для чужого или рабочего репозитория в {project}/profile.md. Потом начни снова.")
    critical = critical[1].lower() == "да"
    for old in (project / "runs").glob("*"):                      # an abandoned run may leave gigabytes behind
        if time.time() - old.stat().st_mtime > 7 * 86400:
            sweep(old)

    path = project / "runs" / f"{datetime.datetime.now():%m%d-%H%M%S-%f}"
    path.mkdir(mode=0o700, parents=True)
    (path / "tmp").mkdir()
    hide = [p for p in map(plain, [*about(known, "Закрыть от проверяющего").split(","), *given.hide]) if p]
    write(path / "run.json", {**empty(), "root": str(root), "mode": "loop" if given.loop else "once", "critical": critical, "where": where, "hide": hide,
                              "git": bool(top), "scope": ["."] if top else [":(literal)" + n for n in files], "paths": paths})
    run = Run(path)
    run.shadow.create()
    now = run.shadow.take()
    everything = set(run.shadow.files(now))
    seen = set(run.shadow.visible(sorted(everything)))
    if base:
        before = run.shadow.call("rev-parse", base + "^{tree}")
        changed = run.shadow.names(before, now)
        if paths:                                                 # somebody else's edits in the same folder are not ours to check
            before = run.shadow.mix(before, now, [n for n in changed if not within(n, paths)])
            changed = [n for n in changed if within(n, paths)]
    else:
        changed = sorted(n for n in everything if within(n, files))
        before = run.shadow.mix(now, None, changed)
    keyed = sorted(run.shadow.keyed(before, now))
    shut, changed = [n for n in changed if n in everything and n not in seen], run.shadow.visible(changed)
    if not changed:
        shutil.rmtree(path)
        fail("Проверять нечего: изменений нет или все они закрыты от проверяющего. Если задача уже в основной ветке, укажи коммит до неё: --base КОММИТ")
    code = [":(literal)" + n for n in changed if not NOT_CODE.search(n)]
    text = "\n".join(line[1:] for line in run.shadow.diff("-U0", before, now, "--", *code).splitlines() if line[:1] in "+-") if code else ""
    delicate = sorted({" ".join(m[0].lower().split()) for m in DELICATE.finditer(text)})
    size = run.shadow.lines(before, now, both=True)
    reasons = ["критичный проект"] * critical + [f"больше {SMALL} строк"] * (size > SMALL) + ["задето: " + ", ".join(delicate[:6])] * bool(delicate)
    coded = run.data["coded"]
    with run.change() as data:
        data.update(before=before, first=now, snap=now, size=size, short=not reasons, shown=now, keyed=keyed, coded=coded)
    run.log(f"начало: {'цикл' if given.loop else 'один раз'}, {size} строк кода, файлов {len(changed)}, путь {'полный' if reasons else 'короткий'}")

    print(f"Запуск: {path}\nИзменение: {size} строк кода. Файлы: {brief(changed)}")
    print(f"Путь: полный ({'; '.join(reasons)})" if reasons else "Путь: короткий")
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
    print(f"Профиль проекта:\n{known}\n\nДо ревью запиши:\n  {path}/request.md    что просил пользователь, его словами\n  {path}/scenarios.md  что должно работать\nПробные файлы держи в {path}/tmp: finish удалит их сам.")


def sweep(path):
    for part in ("copies", "shadow.git", "tmp"):
        remove(path / part)


# ---------------------------------------------------------------- the copy and the task for a reviewer

WIDE = "Ошибка была и до этого изменения — тоже назови её и отметь это."
NARROW = "Сообщай только об ошибках, которые внесло само изменение, и о тех, которые оно пыталось убрать и не убрало. Остальные ошибки вокруг, даже настоящие, здесь не нужны."


def unseen(run, tree, seen=False):
    """What nobody has been told about yet in this state of the code: new files, and files where a key has appeared. "--seen" agrees to what was named the last time, not to what has come since."""
    data, keyed = run.data, sorted(run.shadow.keyed(tree))
    known = {n for state in (data["shown"], data["asked"] if seen else "") if state for n in run.shadow.files(state)}
    fresh, inside = [n for n in run.shadow.visible(run.shadow.files(tree)) if n not in known], [n for n in keyed if n not in data["keyed"] + data["named"] * seen]
    return " ".join([f"Появились новые файлы, и проверяющий их увидит: {listed(fresh, run.path / 'outside.txt')}."] * bool(fresh)
                    + [f"Появились ключи или пароли внутри файлов: {listed(inside, run.path / 'keys.txt')}. Их заменят нули, но пароль попроще скрипт мог не узнать."] * bool(inside)), keyed


def prepare(run, name, seen=False):
    """A folder with the code before and after as two commits. No history, no secrets, no reasons of the author."""
    if not re.fullmatch(r"[\w-]+", name):
        fail("В имени копии могут быть только буквы, цифры, «-» и «_».")
    for wanted in ("request.md", "scenarios.md"):
        if not (run.path / wanted).exists() or not (run.path / wanted).read_text(encoding="utf-8").strip():
            fail(f"Нет файла {run.path}/{wanted}: запиши его до ревью.")
    request = (run.path / "request.md").read_text(encoding="utf-8").strip()
    with run.change() as data:
        now = run.shadow.take()
        fresh, keyed = unseen(run, now, seen)
        data.update({"asked": now, "named": keyed} if fresh else {"shown": now, "keyed": keyed})
    if fresh:
        fail(f"{fresh} Посмотри, нет ли там личного, и повтори команду: лишнее закрой (--hide ШАБЛОН), остальное разреши показать (--seen).")
    needed, megabytes = dependencies(run, now)
    for path in (path for folder in needed for mask in ("*", "bin/*activate*") for path in (Path(data["root"]) / folder).glob(mask) if path.is_file() and not private(path)):
        run.shadow.keys.learn(path.read_text(encoding="utf-8", errors="surrogateescape"))      # settings of an environment: pip.conf may hold the password of a private index, bin/activate somebody's variables
    with run.change() as data:
        last = [r["tree"] for r in data["reviews"] if r["round"] == run.round - 1]
        before = last[0] if last else data["before"]              # from the second round on only the fixes are looked at
        if not last and data["paths"]:                            # what somebody else has changed since the start is not ours either
            before = run.shadow.mix(before, now, [n for n in run.shadow.names(before, now) if not within(n, data["paths"])])
        states = dict(zip(("before", "after"), run.shadow.open(before, now)))
        if states["before"] == states["after"]:
            fail("Нет ни одного изменения, которое проверяющему можно видеть: смотреть нечего." + (" Закрой круг: close." if last else ""))
        data["prepared"][name] = now
        place = run.path / "copies" / name
        remove(place)
        place.mkdir(parents=True)
        env = {"GIT_CONFIG_GLOBAL": "/dev/null", **{f"GIT_{who}_{what}": "a@a" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}
        out("git", "init", "-q", cwd=place, env=env)
        (place / ".git/info").mkdir(exist_ok=True)
        (place / ".git/info/exclude").write_text("\n".join([*HEAVY, "vendor", ".reviewer"]) + "\n")
        for title, tree in states.items():
            for item in place.iterdir():
                if item.name != ".git":
                    shutil.rmtree(item) if item.is_dir() and not item.is_symlink() else item.unlink()
            run.shadow.export(tree, place)
            out("git", "add", "-A", "-f", cwd=place, env=env)
            out("git", "commit", "-q", "--allow-empty", "-m", title, cwd=place, env=env)
        closed = str(len(run.shadow.files(now)) - len(run.shadow.files(states["after"])))
    keyed = run.shadow.keyed(before, now) | set(bring(Path(data["root"]), place, needed if megabytes <= COPY_LIMIT_MB else [], data["hide"], run.shadow.keys))
    if keyed:
        closed += f", скрыты ключи внутри: {listed(sorted(keyed), run.path / 'keys.txt')}"
    for folder in ("tmp", "home"):
        (place / ".reviewer" / folder).mkdir(parents=True, exist_ok=True)
    text = (SKILL / "prompts/review.md").read_text(encoding="utf-8").replace("{where}", data["where"]).replace("{scope}", NARROW if last else WIDE).replace("{request}", request)
    if megabytes > COPY_LIMIT_MB:
        text += f"\nЗависимости не скопированы ({megabytes} МБ), поэтому часть тестов может не запуститься: это не ошибка проекта.\n"
    text = run.shadow.keys.cover(text)
    (run.path / f"task-{name}.md").write_text(text, encoding="utf-8")
    return place, text, now, closed


def dependencies(run, tree):
    """Folders that tests need and git does not know, and how many megabytes they take."""
    root, data = Path(run.data["root"]), run.data
    names = " -o ".join(f"-name {d}" for d in [*HEAVY, "vendor"]).split()
    found = [os.path.relpath(p, root) for p in out("find", str(root), "-maxdepth", "4", "(", *names, ")", "-prune", "-print0", check=False).split("\0") if p]
    files, folders = set(run.shadow.files(tree)), {""}            # what the copy has already; a folder of a nested repository is not in it, so its dependencies are not ours
    for name in files:
        while name := name.rpartition("/")[0]:
            folders.add(name)
    found = [n for n in found if made(root / n) and (root / n).is_dir() and n not in files | folders and os.path.dirname(n) in folders and not hidden(n, data["hide"])
             and (data["git"] or ":(literal)" + n in data["scope"])]
    return found, sum(int(row.split()[0]) for row in out("du", "-smD", *[str(root / n) for n in found], check=False).splitlines()) if found else 0


def bring(root, place, folders, hide, keys):
    """Dependencies go into the copy as files, not as links: through a link a test could change the original. Keys stay out here too, and papers that lie next to the packages.
    Patterns of the project close its dumps in packages as well ("*.sql"), but not what packages live by: "data", "data/*" or "*.json"."""
    for folder in folders:
        out("cp", "-a", os.path.realpath(root / folder), str(place / folder), check=False)
    named = re.sub(r"([*?\[\\])", r"\\\1", str(root))
    for link in out("find", str(place), "(", "-lname", named, "-o", "-lname", named + "/*", ")", "-print0", check=False).split("\0"):
        if link:                                                  # a full path into the project: from here on nothing in the copy leads back there
            target = str(place) + os.readlink(link)[len(str(root)):]
            os.unlink(link)
            os.symlink(target, link)
    for folder in folders:
        top, ours, masks = str(place / folder), [p for p in hide if os.path.basename(folder) + "/" in p], [p for p in hide if re.search(r"\w.*[.*?[]|[.*?[].*\w", os.path.basename(p))]
        for here, _, files in os.walk(top):
            for name in files:
                path = os.path.join(here, name)
                own = path[len(str(place)) + 1:]
                if secret(own) and name != "cacert.pem" or "/.cache/" in own or any(covers(p, own) for p in (ours + masks if {*PERSONAL, "sql"} & {*name.lower().split(".")[1:]} else ours)) or here == top and private(Path(path)):
                    os.unlink(path)
        if (place / folder / "pyvenv.cfg").exists():              # programs and links in it name the folder of the original project
            old, new = re.compile(re.escape(str(root).encode()) + rb"(?![\w.-])"), str(place).encode().replace(b"\\", rb"\\")
            for path in [p for mask in ("bin/*", "lib/python*/site-packages/*.pth", "lib/python*/site-packages/__editable__*") for p in (place / folder).glob(mask)]:
                if path.is_file() and not path.is_symlink() and place / folder in path.resolve().parents and path.stat().st_size < BIG:
                    text = path.read_bytes()
                    if b"\0" not in text and old.search(text):
                        path.write_bytes(old.sub(new, text))
    held = [n for n in out("grep", "-rlaF", "--null", "-f", "-", "--", *folders, cwd=place, data="\n".join(keys.found), nothing=1, fault="Поиск ключей в зависимостях не получился").split("\0") if n] if folders and keys.found else []
    for name in held:                                             # a package of our own may hold the same key as the project. Keys of other people are not looked for: they are public
        path = place / name
        path.chmod(path.stat().st_mode | 0o200)
        path.write_bytes(keys.cover(path.read_bytes().decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape"))
    return held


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


def installed(folder):
    """Is this folder one installed program, like ~/.nvm/versions/node/v20? Not ~/.local, where keys lie as well, and not a project that has a "bin"."""
    marks = ("lib/node_modules", "lib/python3*", "conda-meta", "lib/ruby", "lib/php", "lib/modules", "pkg/tool", "libexec/pyenv")
    return folder not in (Path.home(), Path.home() / ".local") and any(any(folder.glob(m)) for m in marks)


def tools(place, root):
    """What may be read outside the copy: the programs themselves when they live in the home folder, and nothing around them. The project does not decide it."""
    home, allowed = Path.home(), set()
    path = os.pathsep.join(p for p in os.get_exec_path() if root not in (Path(p).resolve(), *Path(p).resolve().parents))
    found = [shutil.which(n, path=path) for n in (CODEX, "node", "npm", "pnpm", "yarn", "bun", "deno", "php", "composer", "python3", "uv", "go", "ruby", "java")]      # Codex starts itself again inside its sandbox
    found += [os.path.realpath(p) for name in (".venv", "venv") for p in [*place.glob(f"{name}/bin/python"), *place.glob(f"*/{name}/bin/python")]]
    for program in {Path(p) for f in found if f for p in (f, os.path.realpath(f))}:
        if home in program.parents and not {place, root} & set(program.parents) and program.is_file() and os.access(program, os.X_OK):
            folder, parts = program.parent.parent, program.parts
            if "node_modules" in parts:
                allowed.add(str(Path(*parts[:parts.index("node_modules") + 1])))
            elif (folder / "pyvenv.cfg").exists():                # an environment may lie right in somebody's project
                allowed |= {str(folder / n) for n in ("bin", "lib", "pyvenv.cfg")}
            else:
                allowed.add(str(folder if installed(folder) else program))
    return sorted(allowed)


def codex(run, place, text):
    """Codex in its own closed sandbox: it sees the copy and the programs, has no network and gets none of our variables."""
    quote = lambda value: json.dumps(str(value), ensure_ascii=False)
    table = lambda rows: "{" + ",".join(f"{k}={v}" for k, v in rows.items()) + "}"
    own = {"HOME": place / ".reviewer/home", "TMPDIR": place / ".reviewer/tmp", "GIT_CONFIG_GLOBAL": "/dev/null", "LANG": "C.UTF-8"}
    readable, corepack = tools(place, Path(run.data["root"])), Path.home() / ".cache/node/corepack"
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
    text, code = explain(limits())
    print(text, flush=True)
    if code:
        run.log(f"ревью не начато. {text}")
        sys.exit(code)
    place, task, tree, closed = prepare(run, "codex", seen)
    print(f"Закрыто от проверяющего файлов: {closed}.", flush=True)
    began = time.time()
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
    print(f"Круг {run.round}, проверял {MODEL} ({EFFORT}): {(time.time() - began) / 60:.0f} мин, команд {commands}.\n\n{text}\n\nПолностью: {run.path}/codex-{run.round}.json")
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
            data["tried"], data["attempts"] = empty()["tried"], 0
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


def decide(data, fixed, passed, total, grown, seen=True):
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
    if loop and often:
        return "СТОП", f"в третий раз чинится одно и то же место: {', '.join(often)}"
    if loop and grown > GROWTH_FROM and grown > data["size"]:
        return "СТОП", f"исправления добавили {grown} строк, а вся задача {data['size']}"
    if loop and number >= ROUNDS:
        return "СТОП", f"прошло кругов: {number}, а чинить всё ещё есть что"
    if not seen:
        return "ГОТОВО", "все сценарии проходят, но исправления лежат только в файлах, закрытых от проверяющего. Их никто не смотрел, скажи об этом в отчёте. Код больше не меняй"
    if loop:
        return "ЕЩЁ КРУГ", "исправления ещё никто не видел: review"
    if number == 1:
        return "ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ", "их ещё никто не видел. " + ("Путь короткий, смотрит Codex: review" if data["short"] else "Путь полный, смотрит второй судья: prepare, потом reviewed")
    return "ГОТОВО", "это одноразовая форма. Последние правки никто не смотрел, скажи об этом в отчёте. Код больше не меняй"


def close(run, given):
    found = re.fullmatch(r"(\d+)/(\d+)", given.scenarios)
    if not found or not 0 <= int(found[1]) <= int(found[2]) or not int(found[2]):
        fail("Сценарии укажи так: --scenarios ПРОШЛО/ВСЕГО, например 5/5")
    still_open(run)
    with run.change() as data:
        root, now = Path(data["root"]), run.shadow.take()
        reviews = lambda: [r for r in data["reviews"] if r["round"] == run.round]
        looked = lambda: len(set(run.shadow.open(reviews()[0]["tree"], now))) == 1        # has a reviewer seen all that may be seen
        if data["rounds"] and not reviews():                      # nothing to look at in this round: then the one before it goes on
            data["rounds"].pop()
            if not looked():
                fail("В этом круге ещё не было ревью.")
        number, mine = run.round, reviews()
        if not mine:
            fail("В этом круге ещё не было ревью.")
        if data["critical"] and data["mode"] == "loop" and number == 1 and all(r["by"].startswith(MODEL) for r in mine):
            fail("Проект критичный: в первом круге кроме Codex смотрит и свежий Opus. Сначала prepare и reviewed.")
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
        verdict, why = decide(data, fixed, int(found[1]), int(found[2]), grown, not looked())
        data["tried"] = {"fixed": fixed, "tree": now}
        if verdict == "ЧИНИТЬ":
            data["attempts"] += 1
        else:
            data["rounds"].append({"fixed": fixed, "scenarios": given.scenarios, "verdict": verdict})
            data["prepared"] = {}                                 # a copy of this round is no review of the next one
        fresh, keyed = unseen(run, now) if verdict in ("ЕЩЁ КРУГ", "ПОСМОТРЕТЬ ИСПРАВЛЕНИЯ") else ("", [])
        data.update({"shown": now, "keyed": keyed} if fresh else {})      # told below, before the next review
    run.log(f"круг {number}: сценарии {given.scenarios}, исправлено: {', '.join(given.fixed) or 'ничего'}. {verdict}: {why}")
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
                if os.path.lexists(root / part) and (part == Path(name) or (root / part).is_symlink() or not (root / part).is_dir()):
                    (aside / part).parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(root / part, aside / part)
        for name in names:
            if name in was:
                run.shadow.call("restore", "--source", data["snap"], "--worktree", "--", ":(literal)" + name)
    back, new = ([n for n in names if (n in was) == known] for known in (True, False))
    said = "; ".join([f"возвращено как было: {', '.join(back)}"] * bool(back) + [f"убрано, до исправления этого не было: {', '.join(new)}"] * bool(new))
    run.log(said)
    print(f"{said[0].upper()}{said[1:]}. То, что лежало на их месте: {aside}")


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
    for name in ("review", "prepare"):
        p[name].add_argument("--hide", nargs="+", default=[])
        p[name].add_argument("--seen", action="store_true")
    p["reviewed"].add_argument("--findings", type=int, required=True)
    p["snap"].add_argument("file", nargs="*")
    p["undo"].add_argument("file", nargs="+")
    for name, wanted in (("reject", ("place", "what", "why")), ("cause", ("place", "what"))):
        for word in wanted:
            p[name].add_argument("--" + word, required=True)
    p["close"].add_argument("--scenarios", required=True)
    p["close"].add_argument("--fixed", nargs="+", default=[])
    commands.add_parser("limits").add_argument("--wait", action="store_true")
    given = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="surrogateescape")              # names and code that are not UTF-8 are printed as they are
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
    if getattr(given, "hide", None):
        with run.change() as data:
            data["hide"] += [p for p in map(plain, given.hide) if p]
    if given.command == "review":
        review(run, given.seen)
    elif given.command == "prepare":
        if given.name == "codex":
            fail("Имя codex занято: в этой копии работает сам Codex.")
        place, _, _, closed = prepare(run, given.name, given.seen)
        print(f"Копия: {place}\nЗадание: {run.path}/task-{given.name}.md\nЗакрыто файлов: {closed}")
    elif given.command == "reviewed":
        still_open(run)
        if given.name not in run.data["prepared"]:
            fail(f"Копии «{given.name}» в этом круге не было: сначала prepare.")
        record(run, run.data["prepared"][given.name], given.name, given.findings)
        remove(run.path / "copies" / given.name)
        remind(run)
    elif given.command == "snap":
        snap(run, given.file)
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
        print(f"Копии и пробные файлы удалены. Журнал: {run.path}/log.md" + (f"\nФайлы, убранные откатом, остались: {run.path}/undone" if (run.path / "undone").exists() else ""))


if __name__ == "__main__":
    main()
