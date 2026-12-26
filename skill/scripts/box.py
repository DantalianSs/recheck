#!/usr/bin/env python3
"""The fence for the helpers of Claude: what they start runs in the sandbox of Codex, so a test cannot wipe or change what does not belong to the copy.

  box.py COPY <<'END' ... END     run the script from stdin. It writes into the copy and into a temporary folder of its own, the rest of the disk it can only read
  box.py --guard                  the hook of the agent recheck-judge: a command that does not go this way is refused, and Read opens only what the helper is given

Only for Linux: on a Mac nobody has tried it, and on Windows bash does not start in that sandbox. Whether it holds, recheck.py finds out before every helper (fence).
"""
import ctypes
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
from pathlib import Path

SELF = Path(__file__).resolve()
# A command can ask another program to do for it what it may not do itself. Such programs listen here: systemd and the desktop, Docker and its relatives, and in /tmp the browser, tmux and others.
DOORS = ("/tmp", "/run/user", "/run/dbus", "/run/docker.sock", "/run/containerd", "/run/podman", "/run/libvirt")
OWN = (".git", ".codex", ".agents", ".aws")                       # in the root of the folder where it works Codex closes these for writing, and also when they do not exist yet
KITCHEN = ("shadow.git", "log.md", "run.json", "codex-*")         # in the folder of a run: what the author has found and done, and every state of the project together with its records
NOWHERE = {"DOCKER_HOST": "unix:///dev/null"}                     # Docker listens in the home folder as well, everywhere in another place
CACHES = {"UV_CACHE_DIR": "uv", "npm_config_cache": "npm", "GOCACHE": "go"}          # these do not start at all when their cache at home is closed for writing
WORD = r"""('[^'\n]*'|"[^"`\\(\n]*"|[\w./~$@%+=:,-]+)"""          # nothing with which a shell would start something else
CALL = re.compile(rf"""\s*python3? +{WORD} +{WORD} *<< *(['"])(\w+)\3 *\n(.*\n)?\4\s*""", re.S)


def form(copy):
    return f"python3 {shlex.quote(str(SELF))} {shlex.quote(str(copy))} <<'END'\nКОМАНДЫ\nEND"


def near(copy):
    """The temporary folder of this copy. Its path is short: a socket does not fit into a long one, and a browser does not start without it."""
    return Path("/tmp", "rc-" + hashlib.sha1(str(copy.resolve()).encode("utf-8", "surrogateescape")).hexdigest()[:12])


def program(name):
    """Only from full paths: a relative one means the folder where we stand, and somebody's code lies there."""
    return shutil.which(name, path=os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p)))


def alone():
    """X11 and others listen at sockets that have no file, so no folder can be closed in front of them. Since Linux 6.12 a program can cut itself and all that it starts off from such sockets of others; before that only the task says to keep away from the screen."""
    libc = ctypes.CDLL(None)
    rules = libc.syscall(ctypes.c_long(444), struct.pack("QQQ", 0, 0, 1), ctypes.c_size_t(24), ctypes.c_long(0))         # landlock_create_ruleset: nothing about files and ports, only the scope of these sockets
    if rules >= 0:
        libc.prctl(38, 1, 0, 0, 0)                                # no new privileges: the kernel asks for this first
        libc.syscall(ctypes.c_long(446), ctypes.c_long(rules), ctypes.c_long(0))          # landlock_restrict_self


def run(copy, script):
    tmp, codex, named = near(copy), program(os.environ.get("RECHECK_CODEX", "codex")), copy.with_name(f"{copy.name}.json")          # prepare has written there where the project itself keeps its records
    if copy.parent.name != "copies" or not (copy.parents[1] / "run.json").is_file() or not named.is_file() or not copy.is_dir():       # everything in it is open for writing
        sys.exit(f"Это не копия, которую сделал recheck prepare: {copy}")
    if not codex:
        sys.exit("Нет программы codex, а песочница её.")
    tmp.mkdir(mode=0o700, exist_ok=True)
    if tmp.is_symlink() or tmp.stat().st_uid != os.getuid():      # the name can be guessed, and /tmp is open to everybody
        sys.exit(f"Папка {tmp} чужая, писать в неё нельзя.")
    for one in (copy / name for name in OWN):
        if copy not in Path(os.path.realpath(one)).parents:       # opened for writing it would open what lies behind it, and with it closed the sandbox does not start
            one.unlink()
            print(f"[ограда: {one.name} — ссылка за пределы копии, с ней песочница не запускается. Из копии она убрана]", file=sys.stderr)
    reasons = json.loads(named.read_text(encoding="utf-8", errors="surrogateescape"))
    shut = {os.path.realpath(path) for path in (*DOORS, *reasons, *(path for mask in KITCHEN for path in copy.parents[1].glob(mask))) if os.path.exists(path)}          # a link cannot be closed itself, the sandbox would not start
    rights = {":minimal": "read", "/": "read", **{path: "none" for path in shut if not shut & {*map(str, Path(path).parents)}},          # nor with something that lies in a folder that is closed already
              **{path: "write" for path in (copy, *(copy / name for name in OWN), tmp.resolve())}}
    profile = "permissions.box={filesystem={" + ",".join(f'{json.dumps(str(path), ensure_ascii=False)}="{right}"' for path, right in rights.items()) + "},network={enabled=true}}"
    env = {**os.environ, **NOWHERE, "TMPDIR": str(tmp), **{name: str(tmp / folder) for name, folder in CACHES.items()}}
    env.pop("DISPLAY", None)
    alone()
    megabytes = max(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") >> 22, 2048)          # a quarter of what the computer has
    limit = [program("systemd-run"), "--user", "--scope", "-q", "-p", f"MemoryMax={megabytes}M", "-p", "MemorySwapMax=0"]
    if not limit[0] or subprocess.run([*limit, "true"], capture_output=True).returncode:
        limit = []
        print("[ограда: предела памяти здесь нет, тяжёлое не запускай]", file=sys.stderr)
    os.nice(15)
    code = subprocess.run([*limit, codex, "sandbox", "-c", profile, "-P", "box", "-C", str(copy), "--", "bash", "-c", script], stdin=subprocess.DEVNULL, env=env).returncode
    code = code if code >= 0 else 128 - code                      # ended by a signal: as a shell tells it
    if code:
        print(f"[ограда: код {code}. " + (f"Похоже, не хватило памяти, здесь её {megabytes} МБ" if limit and code in (137, 143) else
                                          "«Read-only file system» и «Permission denied» вне копии — это ограда, а не ошибка проекта") + "]", file=sys.stderr)
    return code


def good(command):
    """Exactly one call of this file with a text in quotes, and nothing around it: whatever stands outside would run without the fence."""
    call = CALL.fullmatch(command)
    if not call or call[4] in (call[5] or "").split("\n"):        # the shell ends the text at the first such line
        return False
    name = call[1].strip("'") if call[1][0] == "'" else os.path.expandvars(os.path.expanduser(call[1].strip('"')))
    return Path(name).resolve() == SELF


def given(path):
    """Is it something that a helper is given? Read goes past the sandbox, so it opens only the copy, the task, the prompts, temporary files and what Claude Code has saved itself."""
    for run in path.parents:
        if run.parent.name == "runs" and (run / "run.json").is_file():
            return not any(fnmatch.fnmatchcase(path.relative_to(run).parts[0], mask) for mask in KITCHEN)
    return bool({SELF.parents[1], Path("/tmp")} & {*path.parents}) or "tool-results" in path.parts


def guard():
    asked = json.load(sys.stdin)
    reads, what = asked["tool_name"] == "Read", asked["tool_input"]
    if not (given(Path(what["file_path"]).resolve()) if reads else good(what["command"])):
        why = "Не открыто: Read здесь только для копии и задания. Остальное читай командой" if reads else "Не выполнено: команды здесь идут только через песочницу. Повтори"
        why += f" так: весь текст между метками, вокруг них ничего, а сама метка в тексте не встречается.\n{form('ПУТЬ_КОПИИ')}"
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}}))


if __name__ == "__main__":
    if sys.argv[1:] == ["--guard"]:
        guard()
    elif len(sys.argv) == 2:
        sys.exit(run(Path(sys.argv[1]).resolve(), os.fsdecode(sys.stdin.buffer.read())))
    else:
        sys.exit(__doc__)
