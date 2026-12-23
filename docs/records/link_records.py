#!/usr/bin/env python3
"""Make Claude Code deliver the records by itself: python3 docs/records/link_records.py (from the project root)

Everything is derived from the records, nothing is decided here:
- the paths of every area from the map of AGENTS.md go into the head of its file (between the lines "---"), and .claude/rules/<area>.md
  is a link to that file: it comes into the session as soon as the session touches this code, and so do the files that the map
  says to read along with it. Not an "@" import: Claude Code loads imports of all rules at the start of every session;
- the files that the "Фикстура" lines are about are closed from editing in .claude/settings.json, except those whose "менять:"
  says that new cases are added to them.
Agents may not write to .claude/ themselves, so this is a script. Run it again after changing the map or a fixture line.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_records import HEAD, NOT_AREAS, OPEN, delivery, fixture_paths, read_map, records_in  # noqa: E402

root = Path.cwd()
rules = root / ".claude/rules"
wanted = delivery(read_map((root / "AGENTS.md").read_text(encoding="utf-8")))
for old in rules.glob("*.md") if rules.is_dir() else []:
    ours = "docs/records/" in str(old.readlink()) if old.is_symlink() else "@../../docs/records/" in old.read_text(encoding="utf-8")
    if ours and (not old.is_symlink() or f"docs/records/{old.name}" not in wanted):
        old.unlink()
for file, globs in wanted.items():
    area = root / file
    if not area.is_file():  # check_records.py names it
        continue
    text = HEAD.sub("", area.read_text(encoding="utf-8"), count=1)
    text = "---\npaths:\n" + "".join(f'  - "{g}"\n' for g in globs) + "---\n\n" + text
    if text != area.read_text(encoding="utf-8"):
        area.write_text(text, encoding="utf-8")
    link = rules / area.name
    if not link.is_symlink():
        rules.mkdir(parents=True, exist_ok=True)
        link.symlink_to(f"../../{file}")

closed, named = set(), set()
for path in [root / "AGENTS.md", root / "docs/records.md", *sorted((root / "docs/records").glob("*.md"))]:
    if path.is_file() and path.name not in NOT_AREAS:
        for _, kind, line in records_in(path.read_text(encoding="utf-8")):
            if kind == "Фикстура":
                about = {t.partition("::")[0].strip("/") for t in fixture_paths(line)}
                for token in {t.partition("::")[0].strip("/") for t in re.findall(r"`([^`]+)`", line)}:
                    if "/" in token and ((root / token).exists() or list(root.glob(token))):
                        named.add(rule := f"Edit(/{token}{'/**' if (root / token).is_dir() else ''})")
                        if token in about and not OPEN.search(line):
                            closed.add(rule)
settings_file = root / ".claude/settings.json"
settings = json.loads(settings_file.read_text(encoding="utf-8")) if settings_file.is_file() else {}
old = settings.get("permissions", {}).get("deny", [])
deny = [rule for rule in old if rule not in named - closed]
deny += sorted(closed - set(deny))
if deny != old:
    settings.setdefault("permissions", {})["deny"] = deny
    settings_file.parent.mkdir(exist_ok=True)
    settings_file.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"доставка: {len(wanted)} областей, закрыто от правки: {len(closed)}")
