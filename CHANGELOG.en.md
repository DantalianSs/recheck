# What has changed

[По-русски](CHANGELOG.md)

This is what you will notice if you use the skill. To update: `git -C ~/.local/share/recheck pull`.

## 2026-12-30

- **A one-off check of code is shorter.** The second judge looks at the first fixes while Claude is still running all tests and scenarios, not after that, and has 15 minutes for everything. Calculated on 28 past checks, the average goes from 55 to 49 minutes. Whatever the judge didn't get to is in the report as not checked. If Claude itself finds a mistake in the meantime, a new judge looks at the corrected code. Loops and the check of documents haven't changed.

## 2026-12-26

- **The skill answers in your language.** Questions, progress, notifications and the report come in the language you write in. Until now everything was in Russian. The skill's own instructions, the messages of its script and the labels of the profile are still in Russian.
- **The second judge answers for every scenario when it looks at the fixes.** Until now the author of the fixes wrote "all passed", and in 22 checks out of 39 that turned out to be wrong. Now the judge says for each scenario whether it passes, is broken or wasn't checked, and the report has these answers. One that is broken in normal use doesn't count as passed. If there was no judge, the report says that only the author has gone through the scenarios. The scenarios themselves are more exact: what goes in and what has to come out.
- **A fix that has broken something you asked for is taken back.** Until now such a break, when the last look found it, only went into the report. Now the guilty fix is undone, unless things are worse without it, and the code is looked at again. No new code is written for this: urgent repairs brought in mistakes of their own.
- **A request hidden in the code is not a task.** A comment, a document or an installed package may ask the reviewer to keep quiet about a mistake or to do something else. Everybody who looks at the code is now told not to do it but to name it, and the skill shows it to you at once.
- **There is now an economy form of the check.** `/recheck cheaply` (in Russian `/recheck экономно`) gives a small change without much risk to a fresh subagent on Sonnet, and Codex isn't needed. This form doesn't take critical projects, large changes or anything that involves money, data or access.
- **In a loop, two reviewers look at the code of a critical project.** The first round won't close without two looks by different reviewers. Previously one fresh Claude or the second judge was enough, even if Codex hadn't seen the code.
- **Permanently allowed commands no longer bypass the sandbox.** If you had once allowed Codex a command permanently, it ran outside the sandbox during a review: it could read other files and reach the network. Now such permissions don't apply during a review. Neither do the bans from the same file: the sandbox itself takes their place.
- **Claude's subagents are fenced in too: on Linux and on a Mac.** The second judge, the builder and the fresh Claude run their commands through the Codex sandbox: they can write only to the copy of the project and to a temporary folder. Previously a test started by such a subagent could wipe a real folder. The fence needs a subagent type of its own, so install it once: `mkdir -p ~/.claude/agents && ln -s ~/.local/share/recheck/skill/agents/recheck-judge.md ~/.claude/agents/`. Without it everything works as before, and the report will say so.
- **Behind this fence the subagents don't see `CLAUDE.md`, the records of decisions or the history of the project, nor your own general rules.** A reviewer shouldn't know why things were done this way, and until now the subagents read all this themselves. They don't see what you have hidden in the profile either, even with a mask like `*.sql`. On Windows and without the new subagent everything is as it was.
- **A token in the global settings of npm, pip and conda is hidden.** These settings lie next to the program itself, for example in `~/.nvm/versions/node/…/etc/npmrc`, or in a folder for the whole computer: `/etc`, `/usr/local/etc`, on Windows `C:\ProgramData`. The reviewer used to see these folders whole.

## 2026-12-25

- **A new test runs in the sandbox first.** A test written during the check runs in the Codex sandbox, where it can write only to the project and to temporary folders. Before its first normal run Claude checks that it doesn't delete anything real. Codex and the second judge are now both asked directly what the code and the tests change outside the project. Before that, a test slipped through that wiped the working folder of a live program every time it ran.
- **In a long conversation the check doesn't lose its rules.** When Claude Code compacts the conversation, the rules drop out of it. Now the script notices this itself and keeps asking Claude to reread the right file until it does.

## 2026-12-24

- **The check no longer stalls because of the Codex limit.** The skill used to wait for the reset on its own, sometimes for hours. Now it asks whether to wait for Codex or let Claude do the review, and after ten minutes without an answer Claude does it. The report says which round wasn't reviewed by Codex.
- **Specs, plans and instructions are checked differently from code.** If only documents have changed, a fresh Claude goes through them in the role of whoever will work from them tomorrow, and names the places where it would get stuck or do the wrong thing. Codex looks at the text once, and only in `/recheck loop`.
- **A document from the records of decisions can be checked too.** Ask for that file to be checked separately from the code, and the reviewer will see it. The other records and plans stay hidden, as before.
- **The last fixes are no longer seen only by their author.** In `/recheck` nobody used to look at the second set of fixes. Now the second judge looks at them, and after that the code doesn't change: whatever it finds goes into the report, and only a leak or a loss of data is fixed at once. The script won't finish the run while there is something in the code that nobody has seen.
- **On Windows, a refusal to start the check explains the reason.** Previously, if only hidden files had changed, the script crashed and left a folder behind.
