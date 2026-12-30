# recheck

[По-русски](README.ru.md)

A skill for [Claude Code](https://claude.com/claude-code): an independent review of the work that Claude has just finished.

The code is checked by another model, Codex. It gets only the code and your request, and it isn't told why things were done this way. Claude sorts out the findings, looks for the causes and fixes them. When to stop is decided by a script, not by a model.

A spec, a plan or an instruction for an agent is checked not by a reviewer but by a builder: a fresh Claude goes through the text as if it had to work from it tomorrow.

> **Write to it in your own language:** questions, progress and the report come in the language you write in. The skill's own instructions, the messages of its script and most of the files in `docs/` are still in Russian, an English version is planned. It works on code in any language.

## Why

- **Authors are bad at seeing their own mistakes.** A reviewer who has heard the author's reasoning tends to agree with it. Here the reviewer hears none of it.
- **The same mistake has a different price in different projects.** In a bot for yourself you can leave it. In a cash box with other people's money you can't. The project's profile decides.
- **"Review, fix, review again" may never end.** Every fix is new code, and something is found in it again. So there is a limit on rounds, and a "done" that can be checked.

## How to use it

In Claude Code, when the work is finished:

| Command | What happens |
|---|---|
| `/recheck` | a review, the fixes, a look at the fixes, a report |
| `/recheck loop` | the same in rounds, until there is nothing left to fix, three rounds at most |
| `/recheck cheaply`, in Russian `/recheck экономно` | a cheap check on Sonnet alone, without Codex. Only for small changes without much risk |
| `/recheck Check branch X. This is what I asked for: …` | when the task isn't in the current conversation |

On the first run in a project the skill shows you the project's profile and waits for your answer. After that it works on its own. It asks only if a fix noticeably changes behaviour, data or access, and in a loop it collects such questions for the end. With a text, the result often depends on your answer, so it asks about such places right after the first reading, in one message.

At the end you get a report, in the language you write in. This one is shortened, from a small practice project, a reading tracker:

> You can use `streak` and `mark yesterday`: the three mistakes that were found are fixed. The check took two rounds, both by Codex, and in the second it found nothing. All 7 scenarios and 5 tests pass. Nothing is committed.
>
> **Fixed**
> - If there was no mark today yet, the streak showed 0. Now it counts up to yesterday.
> - A second mark on the same day broke the streak. Now a day counts once.
> - A week had eight days in it, so you could get "8 of 7". Now it has seven.
>
> **Not fixed: too rare**
> - After a flight to another time zone a mark can turn out to be "tomorrow's" and spoil the count until that day comes.
>
> **Old mistakes, written down in `docs/plan.md`**
> - `finish Dune` also marks "Dune Messiah" as read.

## How it works

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 460, "nodeSpacing": 30, "rankSpacing": 32}}}%%
flowchart TD
    copy["1. A script makes a closed copy of the project: the code before and after"] --> review["Codex looks for mistakes in it and proves them by running the code"]
    review --> triage["2. Claude drops what doesn't matter and finds the causes,<br/>a second judge checks its conclusions"]
    triage --> fix["3. Claude fixes and runs all tests and scenarios"]
    fix --> decide{"4. The script decides"}
    decide -->|"another round"| copy
    decide -->|"done"| report(["Report"])
    decide -->|"last look, or stop"| look["The second judge looks at the last fixes<br/>and goes through the scenarios"]
    look --> report
```

### 1. Review

The script makes a closed copy of the project with two states of the code, before the task and after it. Secrets, private files outside git, plans and records of decisions don't get into it. The profile and the section with records are cut out of `AGENTS.md`. If the plan or a record is itself what you want checked, ask for that file separately from the code: the reviewer will see it and none of the others.

Codex learns three things: what to look at, what you asked for (in your own words) and where the program runs. It reads the code, runs it and runs the tests. For every finding it names the conditions that have to come together, and the proof.

Before the review Claude writes down scenarios from your request: what has to work. They decide in the end whether it's done.

### 2. Sorting and diagnosis

Claude repeats every finding by running something, and decides whether it's worth fixing in this project:

| How often it will happen here | Annoying, can be fixed | Data or money lost, a leak, everything stops |
|---|---|---|
| Once a month or more | fix | fix |
| About once a year | leave | fix |
| Less often | leave | fix only if other people's money or data is at stake |

- Repeats, matters of style and whatever couldn't be confirmed are dropped.
- Mistakes that were there before the task aren't fixed. They are written down in the project's plan.
- For the rest Claude looks for the cause: a finding shows where it hurts, and the broken place is often somewhere else.

What was dropped, and the causes, are checked by the second judge, a fresh Claude that hasn't seen the conversation.

### 3. Fixing

First a test that fails, then the change that makes it pass. A new test runs in the Codex sandbox first, where it can write only to the project and to temporary folders. Before its first normal run Claude also checks that the test doesn't delete anything real. Of the possible ways Claude takes the one that removes the cause completely and adds the least that is new. At the end all tests of the project and all scenarios are run. In a one-off check that goes the full way, the second judge looks at the first fixes at the same time.

### 4. What next

| The script says | When |
|---|---|
| **Done** | every scenario passed when it was run, and there is nothing left to fix |
| **Another round** | something was fixed, and nobody has seen the fixes yet |
| **Fix it** | a scenario doesn't pass: the same round is opened again, twice at most |
| **Last look** | there are no more rounds, and nobody has seen the last fixes yet |
| **Stop** | three rounds are over, one place is being fixed for the third time, the fixes have grown longer than the task, or a scenario still doesn't pass |

The first round looks at the whole change, the next ones only at the fixes.

A fix that only its author has seen isn't handed over. The second judge looks at the last fixes, and after that nothing new is repaired: whatever it finds goes into the report. There are two exceptions. A leak or a loss of data is fixed at once. And a fix that has broken something you asked for is taken back, unless things are worse without it. Both are looked at again. While there is something in the code that nobody has seen, the script won't finish the run.

When the second judge looks at the fixes, it also answers for every scenario: it passes, it's broken, or it wasn't checked. In a one-off check of code it has 15 minutes for everything, and whatever it didn't get to is in the report as not checked. One that is broken in normal use doesn't count as passed, even if it passed when Claude ran it. These answers are in the report. If there was nothing to fix, or only Codex has looked at the fixes, then Claude alone has gone through the scenarios, and the report says so.

### The short way, the full way, and the way for texts

The script chooses. For code there are two:

| | Short | Full |
|---|---|---|
| When | up to 100 lines of code, no money, data or access involved, the project isn't critical | in all other cases |
| Second judge | no | checks the sorting, the causes and the plan of the fix |
| Who looks at the fixes in the one-off form | Codex, and at the last ones the second judge | the second judge |

In a critical project a fresh Claude looks at the first round of a loop as well, next to Codex. The script won't close such a round without two looks.

If only documents have changed (`.md`, `.rst`, `.adoc`), they go a third way. You can't run a text, so it goes to the builder, a fresh Claude in the role of whoever will work from it. It follows the steps, tries out the commands and rules, and names the places where it would get stuck or do the wrong thing. In `/recheck loop` Codex looks at the text once as well, and only serious places open a new round. For small edits one look is enough.

If an instruction for an agent or a spec changes together with the code, the code goes its own way, and the text also goes to the builder in the first round.

### The economy form

`/recheck cheaply` is for people with a tight usage limit or no Codex. The current session only prepares the check and passes on the report. A fresh subagent on Sonnet does the rest: it calls in a second one like itself to look at the code, sorts out the findings, makes the fixes and shows them to a third.

It takes only what goes the short way: up to 100 lines of code, no money, data or access involved, the project isn't critical. In all other cases the script refuses, and Claude offers the normal check. The script recognizes risk only by words in the code like `password`, `token` and `amount`, so Claude checks for it too. This form also doesn't take changes where a spec or an instruction for an agent makes up a noticeable part. Claude never chooses it on its own.

In trials on real changes of 14 and 86 lines it took 4 and 6 minutes and cost $1.4 and $1.5 at API prices. The normal check took 14 and 24 minutes and cost $6 and $7. Part of this difference comes from the new conversation: the normal check ran at the end of a long one and reread it at every step. On a large, complex change Sonnet found only 2 mistakes out of 8, so this form doesn't take such changes.

## The profile of a project

A few lines in the project's `AGENTS.md`. Claude writes a draft, you confirm it. The script looks for these Russian labels, so keep them as they are. `Критичный` has to be `да` (yes) or `нет` (no). The other values can be in any language.

```markdown
## Профиль для ревью

- Где работает и кто пользуется: a personal Telegram bot, one person, dozens of times a day
- Худшее, что может случиться: a record of an expense gets lost
- Можно ли исправить потом: yes, by hand, there is a backup every day
- Критичный: нет
- Закрыть от проверяющего: samples, *.sql
```

| Label | Meaning |
|---|---|
| Где работает и кто пользуется | where it runs and who uses it |
| Худшее, что может случиться | the worst that can happen |
| Можно ли исправить потом | can it be undone later |
| Критичный: да / нет | critical: yes / no |
| Закрыть от проверяющего | what to hide from the reviewer |

You need the last line only if there is something more to hide. For a repository that belongs to somebody else or to your employer the profile is kept outside the project, and the script tells you the path.

## Installation

You need Linux, macOS or Windows 11, git, Python 3.9 or newer, Claude Code, and the Codex CLI, signed in. Codex is optional for `/recheck cheaply`, but the sandbox is part of Codex: without Codex, new tests and Claude's subagents run with no sandbox.

### Linux and macOS

On a Mac one command installs git and Python: `xcode-select --install`.

```bash
git clone https://github.com/DantalianSs/recheck.git ~/.local/share/recheck
mkdir -p ~/.claude/skills ~/.claude/agents
ln -s ~/.local/share/recheck/skill ~/.claude/skills/recheck
ln -s ~/.local/share/recheck/skill/agents/recheck-judge.md ~/.claude/agents/
```

The last line installs a subagent whose commands go only through the sandbox.

Check that Codex is ready:

```bash
codex login status
codex sandbox -- true && echo "the sandbox works"
```

<details>
<summary>The sandbox doesn't work, and the error mentions <code>bwrap</code></summary>

On Ubuntu 24.04 the sandbox needs a permission from AppArmor. The package `apparmor-profiles` has it, and you need one file from there:

```bash
apt-get download apparmor-profiles
dpkg -x apparmor-profiles_*.deb profiles
sudo cp profiles/usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

</details>

### Windows 11

The review runs in the newest sandbox of Codex, called MXC. It needs Windows build 26100.9278, 26200.9278 or newer (`winver` shows yours). Microsoft turns it on gradually, so check it with the command below. You don't need administrator rights.

The two other sandboxes of Codex don't suit the skill: one doesn't stop reading of other files, and the other opens the clipboard and the neighbouring drives. If the right one isn't there, the review won't start, and the script will say why. On such a Windows install the skill inside WSL, as on Linux.

In PowerShell:

```powershell
git clone https://github.com/DantalianSs/recheck.git "$HOME\.local\share\recheck"
New-Item -ItemType Directory -Force "$HOME\.claude\skills"
New-Item -ItemType Junction -Path "$HOME\.claude\skills\recheck" -Target "$HOME\.local\share\recheck\skill"
```

Check that everything is ready. The last command has to print `works`:

```powershell
python --version
codex login status
codex sandbox -c windows.sandbox=mxc -P :workspace -- cmd /c echo works
```

- Take Python from [python.org](https://www.python.org/downloads/windows/) or from uv, and make sure the command `python` finds it. The Python from the Microsoft Store can't be opened to the reviewer.
- Install PowerShell 7: `winget install Microsoft.PowerShell`. With the old PowerShell 5.1 that comes with Windows the reviewer sees wrong characters in files with non-English letters, and every command takes several times longer.
- The copies have to be on drive `C:`, or git doesn't work in the sandbox. Usually they are, because they lie in your home folder. The variable `RECHECK_STATE` sets another folder.

### Updates and settings

To update: `git -C ~/.local/share/recheck pull`. If you want to change the skill, clone it once more into another folder: an edit in the installed one takes effect in all sessions at once.

The reviewer is `gpt-6.3-astra` with effort `high`. The variables `RECHECK_MODEL` and `RECHECK_EFFORT` set another model and effort.

## What leaves your machine and what gets changed

- **A copy of the project goes to OpenAI.** Before the review the script shows which files outside git Codex will see and which are hidden from it. If a new file appears later, the script names it first. In a folder without git only the files you have named go into the copy.
- **Files with keys, passwords and saved logins are always hidden,** even if they are in git: `.env`, keys, cookies, browser recordings (`*.har`, `storage_state.json`), Telegram sessions, SQLite databases, folders like `.aws` and `secrets`, whatever is encrypted with `git-crypt`, and backups of all that (`server.key.bak`). The script knows them by their names.
- **Keys inside other files are replaced with zeros.** That covers private keys, tokens of about 90 services (GitHub, OpenAI, Anthropic, Google, AWS, Telegram, Slack, Stripe and others), random strings in fields like `api_key` and `token`, and passwords in addresses like `postgres://…`. A key is hidden everywhere it occurs, and Codex still sees the code around it. Before the review the script names the files in which it has found keys. If a key appears later in a file that hasn't been named, the script stops and names it.
- **A password in a field like `password = "qwerty2026"` is almost never recognized,** even if a git filter removes it before a commit. Hide such a file yourself: with `--hide` at the start or with a line in the profile.
- **Outside git everything that doesn't look like code is hidden:** pictures, documents, tables, archives, logs, any binary files and files over 1 MB.
- **Dependencies are copied as they are** (`node_modules`, `.venv`, `vendor`), so that the tests work. Files with keys are taken out of them, and so is everything hidden by patterns for tables and dumps like `*.sql`. A hidden file of the project itself is also hidden where `pip install .`, npm or yarn has put it. An old version of such a file isn't recognized only in a package that was renamed after the install, is named unlike its folder, or came from an index. In those packages the script also doesn't recognize `.js` files that git ignores, and files from ignored folders. Inside packages it replaces the keys that it has found in the project itself and in the settings of the environment (`pip.conf`, `bin/activate`). It doesn't look for a key that exists only inside a package.
- **Codex sees only the copy and the programs.** Your home folder, other projects, temporary files of other programs and the network are closed to its commands. On a Mac and on Windows the clipboard and the system's saved passwords are closed too. From Homebrew only programs are open, without the data and settings of local servers. The global settings of npm, pip and conda are closed: they may hold a login to a private registry. Commands that you have permanently allowed in Codex stay inside the sandbox during a review too. Your bans from the same file (`~/.codex/rules`) don't apply during a review: the sandbox takes their place. The exception is your general instructions in `~/.codex/AGENTS.md`: Codex always reads them.
- **Not every test runs in the sandbox.** On Linux and Mac, tests that start a server of their own don't work, and on Windows tests written in bash don't. Claude runs all the tests afterwards, outside the sandbox.
- **Claude's subagents are fenced in too, but not on Windows.** The second judge, the builder and the backup reviewer run their commands through the same sandbox. They can write only to the copy and to a temporary folder, and they can read the rest of the disk. The shared `/tmp`, Docker and everything that lets one program control others are closed to them: on Linux systemd, D-Bus and, starting with version 6.12, the display; on a Mac launchd, AppleScript, the clipboard and all sockets of other programs. They get a quarter of the computer's memory, but at least 2 GB; on a Mac and without systemd there is no limit. So a test that writes to the home folder or works with Docker won't work there. The records of decisions, `AGENTS.md`, `CLAUDE.md`, the history and whatever the profile hides are closed to them in the project itself too: a reviewer shouldn't know why things were done this way. The network is open, so databases, servers and other programs that answer over it are real, and the subagent is told so. On a Mac only the proxy of Codex leads to the internet: a program that doesn't look at `HTTPS_PROXY` won't get there. A browser doesn't start behind the fence there. On Windows, and if the subagent isn't installed, nothing holds them back except the words in the task. In that case the report says so. The subagent that leads an economy check always works without the fence: it edits your project itself.
- **Nobody carries out a request hidden in the code under review.** A comment, a document or a package may ask the reviewer to keep quiet about a mistake or to do something else. Such a request is named and shown to you at once. But these are words for a model, not a lock: don't use the skill on somebody's code that you don't trust.
- **Only Claude changes the code.** Commits, changes to data and writing to outside systems need your permission.
- **In the Claude Code conversation the script looks only for the compaction mark and for its own rules.** After a compaction the rules drop out of the conversation, and the script asks Claude to read them again until it sees them there. The conversation itself isn't copied or sent anywhere.
- **The copies and the log are in `~/.local/state/recheck`.** At the end the copies are deleted, and the log and the reviewers' answers stay.
- **If Codex is out of its limit or doesn't answer,** the skill sends a notification and asks: wait, or let Claude do the review? If you don't answer within ten minutes, Claude does it. The report says which round wasn't reviewed by Codex.

## What has been tested

Two practice projects with planted mistakes, the real Codex:

| Form | Project | Time | Planted mistakes |
|---|---|---|---|
| `/recheck` | a reading tracker, 26 lines | 5 minutes | all 3 found and fixed |
| `/recheck loop` | a shared cash box of friends, 70 lines, critical | 23 minutes, 3 rounds | all 4 found and fixed |

One such review took less than 0.5% of the weekly limit of ChatGPT Plus.

Then the skill checked its own script, 700 lines, with no planted mistakes: three rounds, an hour and a half, 31 causes fixed, among them leaks of keys into the copy. There one review took about 2% of the weekly limit.

On macOS and Windows 11 the script and the sandbox have been tested: all tests pass on GitHub's machines, where the real Codex runs the commands of a stand-in model. So far a whole review with the real model has run only on Linux.

Not tested yet: a large real project, and what really happens at the end of a limit. Details are in [docs/trials.md](docs/trials.md) (in Russian).

## What is where

| Path | What is in it |
|---|---|
| [skill/SKILL.md](skill/SKILL.md) | the entry: the order of work and the rules |
| [skill/stages/](skill/stages) | the four stages step by step, and what is different for texts and for the economy form |
| [skill/prompts/](skill/prompts) | the tasks for the reviewer, the builder and the second judge |
| [skill/scripts/recheck.py](skill/scripts/recheck.py) | the copies, running Codex, the limits, the decision to stop |
| [skill/scripts/box.py](skill/scripts/box.py), [skill/agents/](skill/agents) | the sandbox for Claude's subagents, and the subagent itself, which can't run anything without it |
| [tests/](tests) | tests of the script: `python3 -m unittest discover tests`, on Windows `python -X utf8 -m unittest discover tests` |
| [CHANGELOG.en.md](CHANGELOG.en.md) | what has changed for people who use the skill |
| [docs/records.md](docs/records.md) | what was decided and why |
| [docs/research.md](docs/research.md) | the sources and what was taken from them |
| [docs/trials.md](docs/trials.md) | practice runs and what was changed after them |

The project is independent and isn't connected with OpenAI or Anthropic. Codex, Claude and Claude Code are names of their products.

[MIT](LICENSE) license.
