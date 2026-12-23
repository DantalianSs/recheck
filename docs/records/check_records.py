#!/usr/bin/env python3
"""Check the records of a project. Never changes them.

    python3 docs/records/check_records.py            problems and notes, exit code 1 if there are problems
    python3 docs/records/check_records.py --stats    the same and the number of records by area and kind
    python3 docs/records/check_records.py --areas FILE...   which areas these files belong to, by the map in AGENTS.md

Run it from the project root. Records are the lines that start with "- " in docs/records/*.md (or in docs/records.md,
one section per area) and in the section "Для всего проекта" of AGENTS.md.
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

KINDS = ("Инвариант", "Контракт", "Фикстура", "Решение", "Допущение", "Вопрос")
WHO = re.compile(r"пользовател|владел|выбор агента|кто решил", re.IGNORECASE)
DATE = re.compile(r"20\d\d-\d\d-\d\d")
CODEX_LIMIT = 32 * 1024  # Codex reads no more than this from all instruction files together
FILE_LIMIT = 45_000      # characters; a longer area file does not fit into one read
NOT_AREAS = {"README.md", "REVIEW.md", "MOVE.md", "AGENTS-section.md", "move.md", "verify-move.md", "fate.md", "AGENTS-pointer.md"}
root = Path.cwd()
problems, notes = [], []


def glob_regex(glob):
    """A path pattern as in .claude/rules: ** crosses folders, * does not."""
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "{" and "}" in glob[i:]:
            end = glob.index("}", i)
            out, i = out + "(?:" + "|".join(re.escape(x) for x in glob[i + 1:end].split(",")) + ")", end + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out + r"(?:/.*)?\Z")


def project_files():
    skip = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
    found = []
    stack = [root]
    while stack:
        for path in stack.pop().iterdir():
            if path.name in skip:
                continue
            if path.is_dir() and not path.is_symlink():
                stack.append(path)
            else:
                found.append(path.relative_to(root).as_posix())
    return found


def records_in(text):
    """(line number, kind or None, line) for every record line, code blocks left out."""
    fenced = False
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if fenced or not line.startswith("- "):
            continue
        first = re.match(r"- \**([А-Яа-яЁё]+)\**[.:\s]", line)
        yield number, first.group(1) if first and first.group(1) in KINDS else None, line


def read_map(agents):
    """Rows of the map: patterns of the area, its file, files to read along with it."""
    rows = []
    for line in agents.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.startswith("|") else []
        if len(cells) >= 2 and re.search(r"docs/records", cells[1]):
            files = re.findall(r"docs/records(?:/[\w-]+)?\.md", cells[1])
            along = re.findall(r"docs/records/[\w-]+\.md", " ".join(cells[2:]))
            rows.append((re.findall(r"`([^`]+)`", cells[0]), files[0] if files else "", along))
    return rows


HEAD = re.compile(r"\A---\n.*?\n---\n+", re.DOTALL)  # the head of an area file: the paths of its code, written by link_records.py


def delivery(rows):
    """{area file: paths whose code brings it}: its own paths and those of the areas that say to read it along."""
    wanted = {}
    for globs, file, along in rows:
        for name in [file, *along] if globs and file and file != "docs/records.md" else []:
            wanted.setdefault(name, []).extend(g.strip("/") for g in globs if g.strip("/") not in wanted.get(name, []))
    return wanted


OPEN = re.compile(r"менять:[^.]*\b(добав|допол|дописыв)", re.IGNORECASE)  # such a fixture grows in normal work and stays open


def fixture_paths(line):
    """What a fixture line is about: the paths before the first dash. Further on it may name scripts and tests."""
    return [t for t in re.findall(r"`([^`]+)`", line.split(" — ")[0]) if "/" in t or "." in t]


def check_line(where, kind, line, closed):
    def tokens(label):
        tail = re.search(label + r"\s*(.*)", line, re.IGNORECASE)
        return re.findall(r"`([^`]+)`", tail.group(1)) if tail else None

    if kind is None:
        problems.append(f"{where}: строка не начинается с вида записи")
        return
    if kind in ("Инвариант", "Контракт"):
        tests = tokens("тест:")
        if tests is None:
            problems.append(f"{where}: {kind} без «тест:»")
        elif not tests and not re.search(r"тест:\s*(нет|вручную)", line, re.IGNORECASE):
            problems.append(f"{where}: после «тест:» нет ни пути, ни «нет, вручную»")
        for test in tests or []:
            path, _, name = test.partition("::")
            if "/" not in path and "." not in path:
                continue
            if not (root / path).is_file():
                problems.append(f"{where}: теста {path} нет")
            elif name and name.split("::")[-1].strip("«»\"' ") not in (root / path).read_text(encoding="utf-8", errors="replace"):
                problems.append(f"{where}: в {path} нет «{name}»")
    if kind == "Фикстура":
        paths = fixture_paths(line)
        if not paths:
            problems.append(f"{where}: Фикстура без пути к файлу")
        elif not any((root / p.rstrip("/*")).exists() or list(root.glob(p.strip("/"))) for p in paths):
            problems.append(f"{where}: файла {paths[0]} нет")
        elif not OPEN.search(line) and not any(rule.match(p.strip("/")) or rule.match(p.strip("/") + "/x") for rule in closed for p in paths):
            problems.append(f"{where}: {paths[0]} не закрыт от правки в .claude/settings.json")
        if not re.search(r"менять:", line, re.IGNORECASE):
            problems.append(f"{where}: Фикстура без «менять:»")
    if kind == "Решение" and not (WHO.search(line) and DATE.search(line)):
        problems.append(f"{where}: в Решении не сказано, кто решил и когда")
    if kind == "Допущение" and not re.search(r"проверить:", line, re.IGNORECASE):
        problems.append(f"{where}: Допущение без «проверить:»")
    if kind == "Вопрос" and not re.search(r"когда:", line, re.IGNORECASE):
        problems.append(f"{where}: Вопрос без «когда:»")


def main():
    agents_file = root / "AGENTS.md"
    if not agents_file.is_file():
        sys.exit("нет AGENTS.md: запусти из корня проекта")
    agents = agents_file.read_text(encoding="utf-8")
    rows = read_map(agents)
    if "--areas" in sys.argv:
        for name in sys.argv[sys.argv.index("--areas") + 1:]:
            hit = [Path(file).stem for globs, file, _ in rows if any(glob_regex(g.strip("/")).match(name) for g in globs)]
            print(name, "->", ", ".join(hit) or "ни одной")
        return
    size = len(agents_file.read_bytes())
    if size > CODEX_LIMIT:
        problems.append(f"AGENTS.md: {size} байт, Codex читает не больше {CODEX_LIMIT}")
    elif size > CODEX_LIMIT // 2:
        notes.append(f"AGENTS.md: {size} байт, лучше до {CODEX_LIMIT // 2}")

    settings = root / ".claude/settings.json"
    deny = json.loads(settings.read_text(encoding="utf-8")).get("permissions", {}).get("deny", []) if settings.is_file() else []
    closed = [glob_regex(m.group(1).strip("/")) for m in (re.match(r"(?:Edit|Write)\((.+)\)", rule) for rule in deny) if m]

    single, folder = root / "docs/records.md", root / "docs/records"
    files = [single] if single.is_file() else sorted(p for p in folder.glob("*.md") if p.name not in NOT_AREAS)
    counts, seen = {}, {}
    shared = agents.partition("### Для всего проекта")[2].split("\n## ")[0].split("\n### ")[0]
    for name, text in [("AGENTS.md", shared)] + [(p.relative_to(root).as_posix(), p.read_text(encoding="utf-8")) for p in files]:
        counts[name] = Counter()
        if len(text) > FILE_LIMIT:
            problems.append(f"{name}: {len(text)} знаков, не читается за один раз; раздели область")
        for number, kind, line in records_in(text):
            check_line(f"{name}:{number}" if name != "AGENTS.md" else f"AGENTS.md «{line[2:42]}…»", kind, line, closed)
            counts[name][kind or "?"] += 1
            if line in seen:
                problems.append(f"{name}:{number}: повтор строки из {seen[line]}")
            seen[line] = name

    everything = project_files()
    mapped = {file for _, file, _ in rows}
    for path in files:
        name = path.relative_to(root).as_posix()
        if name not in mapped:
            problems.append(f"{name}: нет в карте AGENTS.md")
    for globs, file, along in rows:
        for name in [file, *along]:
            if not (root / name).is_file():
                problems.append(f"карта: файла {name} нет")
        paths = [g.strip("/") for g in globs]
        for glob in paths:
            if not any(glob_regex(glob).match(name) for name in everything):
                problems.append(f"карта: под {glob} нет ни одного файла")
    for file, globs in delivery(rows).items() if not single.is_file() else []:
        link = root / ".claude/rules" / Path(file).name
        head = HEAD.match((root / file).read_text(encoding="utf-8")) if (root / file).is_file() else None
        if not link.is_symlink() or link.resolve() != (root / file).resolve():
            problems.append(f"нет ссылки .claude/rules/{link.name}: записи области не придут сами")
        elif re.findall(r'^  - "(.+)"$', head.group(0) if head else "", re.MULTILINE) != globs:
            problems.append(f"{file}: пути в начале файла не сходятся с картой")
    if single.is_file() and "@docs/records.md" not in agents:
        problems.append("AGENTS.md: нет вставки @docs/records.md")

    if "--stats" in sys.argv:
        for name, count in counts.items():
            print(f"{name}: {sum(count.values())} | " + ", ".join(f"{k} {n}" for k, n in count.most_common()))
        total = sum(counts.values(), Counter())
        print(f"всего: {sum(total.values())} | " + ", ".join(f"{k} {n}" for k, n in total.most_common()))
    for line in problems:
        print("проблема:", line)
    for line in notes:
        print("заметка:", line)
    print(f"проблем {len(problems)}, заметок {len(notes)}")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
