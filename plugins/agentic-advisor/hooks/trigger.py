"""Gets the skill run at the start of a code task, so the repo is graded before code is written.

  UserPromptSubmit: a prompt with a ticket key or a code-task word gets a note telling the agent to run the skill, once
    per session and repo.
  PreToolUse on Read/Grep/Glob: the skill ran but printed no verdict line (at low effort it can stay in thinking):
    remind the agent once. The call still runs.
  PreToolUse on an edit or a subagent spawn: held until this repo has a verdict line, at most 3 times, then until a
    medium or high grade has its file-level line, at most twice. It never becomes a wall.
  PostToolUse on Bash: shows the user the verdict line the agent printed, even when the call is collapsed.

It makes no LinearB call, always exits 0, and lets the work through whenever it isn't sure.
"""

import json
import os
import re
from enum import Enum

import hooklib
import org_settings
from hooklib import Hook, HookEvent, git, log
from transcript import EFFORT, GRADED, RAW_RUN, SUBAGENT_TOOLS, TYPED, blocks, is_doc, is_skill_call, is_skill_read, message
from transcript import printed_lines, raw_lines, text_of
from trigger_texts import FILE_LINE, GUIDANCE, HINT, NO_LINE, NOT_RUN, REMINDER

ANSWERED = re.compile(rf"LinearB: .+ (?:{EFFORT}|skipped \(not a code task\))")
SHOWN = re.compile(rf"> (?:LinearB: .+ {EFFORT}|LinearB phase 2 — .+)")
LOW = re.compile(r"(?:→|->) low[;)]|Kept effort \(low[;)]| LOW effort")
FILE_FINDING = re.compile(r"target [^ ;)]+: ")
PHASE_2 = "LinearB phase 2 — "
AUTO_FIX = re.compile(r"auto[- ]?fix", re.I)
CODE_TASK = re.compile(
    r"\b(fix|fixes|fixing|fixed|implement|implementing|refactor|refactoring|hotfix|bug ?fix|debug|patch|endpoint|migration)\b",
    re.I,
)
READ_TOOLS = {"Read", "Grep", "Glob"}
READ_ONLY_AGENTS = {"Explore", "Plan", "claude-code-guide", "statusline-setup"}
MAX_HOLDS, MAX_FILE_HOLDS = 3, 2
TYPED_RUN = {"type": "typed_run"}  # a typed /agentic-advisor, among the assistant's blocks


class Verdict(Enum):
    """What the latest verdict line of a repo says."""

    MISSING = 1
    SKIPPED = 2  # not a code task
    GRADED = 3
    NEEDS_FILE_LINE = 4  # a medium or high grade without its file-level line


def reply(event, **fields):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, **fields}}))


def deny(reason):
    reply(HookEvent.PRE_TOOL, permissionDecision="deny", permissionDecisionReason=reason)


def skill_runs(transcript):
    """How many lines start the skill, the agent's or a typed /agentic-advisor, told without parsing them."""
    if not os.path.isfile(transcript):
        return 0
    lines = raw_lines(transcript, b"agentic-advisor")
    typed = re.compile(TYPED.pattern.encode())
    return sum(
        1
        for line in lines
        if (re.search(rb'"role"\s*:\s*"assistant"', line) and RAW_RUN.search(line))
        or (re.search(rb'"role"\s*:\s*"user"', line) and typed.search(line) and b'"tool_result"' not in line)
    )


def said(transcript):
    """The assistant's blocks that start the skill or may hold a verdict, and a TYPED_RUN for each typed start. Raises
    ValueError when a line can't be parsed, so the caller lets the work through."""
    found = []
    with open(transcript, "rb") as f:
        for raw in f:
            if b"agentic-advisor" in raw or b"LinearB" in raw or not raw.endswith(b"\n"):
                msg = message(json.loads(raw))
                content = msg.get("content") if msg.get("role") == "assistant" else None
                if msg.get("role") == "user" and not blocks(msg.get("content"), "tool_result"):
                    found += [TYPED_RUN] if TYPED.search(text_of(msg.get("content"))) else []
                found += [x for kind in ("text", "tool_use") for x in blocks(content, kind)] if content else []
    return found


def latest_run_answered(found, pattern):
    """Whether the latest run of the skill was followed by a line of this shape. True when it never ran."""
    calls = [i for i, x in enumerate(found) if x is TYPED_RUN or is_skill_call(x)]
    start = calls[-1] if calls else next((i for i, x in enumerate(found) if is_skill_read(x)), None)
    return start is None or any(pattern.search(line) for x in found[start + 1 :] for line in printed_lines(x))


def repo_state(found, names):
    """(Verdict, phase 2 lines) by the latest verdict line naming this repo."""
    lines = [line for x in found for line in printed_lines(x)]

    def names_repo(line):
        return not names or any(
            f"LinearB: {n} " in line or (re.search(r"LinearB: [^ ]+/", line) and f"/{n} " in line) for n in names
        )

    at = next((i for i in range(len(lines) - 1, -1, -1) if ANSWERED.search(lines[i]) and names_repo(lines[i])), None)
    if at is None:
        return Verdict.MISSING, []
    if not GRADED.search(lines[at]):
        return Verdict.SKIPPED, []
    if FILE_FINDING.search(lines[at]) or LOW.search(lines[at]):
        return Verdict.GRADED, []
    return Verdict.NEEDS_FILE_LINE, [line for line in lines[at + 1 :] if PHASE_2 in line]


def names_file(line, path, root, names):
    """Whether a phase 2 line names the edited file, this repo, or a file in it."""
    named = line.split(PHASE_2, 1)[1].split(": ", 1)[0]
    for word in re.split(r"[\s,+&`']+", named):
        if not word:
            continue
        if word == os.path.basename(path) or os.path.exists(os.path.join(root, word.lstrip("/"))):
            return True
        if any(word == n or word.startswith(n + "/") for n in names) or git(
            root, "ls-files", "--", f":(glob)**/{word}"
        ):
            return True
    return False


class Markers:
    """What was already done in this session and repo, as small files in the private state folder."""

    def __init__(self, hook, root):
        self.base = hook.state_file("__" + (hooklib.sha1(root)[:12] if root else "norepo"))

    def handled(self):
        return os.path.isfile(self.base + ".done")

    def mark_handled(self):
        try:
            open(self.base + ".done", "w").close()
        except OSError:
            pass

    def hold(self, kind, most):
        """Counts one more hold of this kind: its number, or 0 when the limit is reached or it can't be recorded."""
        path = f"{self.base}.{kind}"
        try:
            with open(path) as f:
                count = int(f.read())
        except (OSError, ValueError):
            count = 0
        if count >= most:
            return 0
        try:
            with open(path, "w") as f:
                f.write(str(count + 1))
        except OSError:
            return 0
        return count + 1


def repo_root(folder):
    return git(folder, "rev-parse", "--show-toplevel")


def on_prompt(hook):
    ticket = hooklib.TICKET.search(hook.prompt)
    if ticket:
        why = f"This looks like the start of a repo-scoped code task (Jira ticket {ticket.group(0)} referenced)."
    elif CODE_TASK.search(AUTO_FIX.sub("", hook.prompt)):
        why = "This looks like a code-writing task."
    else:
        return
    markers = Markers(hook, repo_root(hook.folder))
    if markers.handled():
        return
    markers.mark_handled()
    reply(HookEvent.PROMPT, additionalContext=f"{why} {GUIDANCE}")
    log(f"UserPromptSubmit: nudged the agent to run the skill ({'ticket key' if ticket else 'code-task keywords'})")


def on_read(hook):
    runs = skill_runs(hook.transcript)
    done = hook.state_file(f".{runs}.vdone")
    if not runs or os.path.isfile(done):
        return
    answered = latest_run_answered(said(hook.transcript), ANSWERED)
    open(done, "w").close()  # once per run, so a second repo's run is checked too
    if not answered:
        log("PreToolUse: reminded the agent to print the verdict line")
        reply(HookEvent.PRE_TOOL, additionalContext=REMINDER)


def on_work(hook):
    """An edit or a subagent spawn."""
    path, where = "", hook.folder
    if hook.tool in SUBAGENT_TOOLS:
        if hook.tool_input.get("subagent_type") in READ_ONLY_AGENTS:
            return
    else:
        path = str(hook.tool_input.get("file_path") or "")
        if not path or is_doc(path):
            return
        where = os.path.dirname(path) or "."
        while not os.path.isdir(where) and os.path.dirname(where) != where:  # a Write can create its folder
            where = os.path.dirname(where) or "."
    root = repo_root(where)
    if not root:
        return

    # Only a line naming this repo counts, by its remote's or its folder's name: clones and worktrees can differ.
    url = git(where, "config", "--get", "remote.origin.url")
    remote = re.split(r"[/:]", url[: -len(".git")] if url.endswith(".git") else url)[-1]
    names = [n for n in (remote, os.path.basename(root)) if n]
    ran = skill_runs(hook.transcript) > 0
    verdict, file_lines = repo_state(said(hook.transcript), names) if ran else (Verdict.MISSING, [])
    markers = Markers(hook, root)

    if verdict in (Verdict.GRADED, Verdict.NEEDS_FILE_LINE):
        markers.mark_handled()  # later prompts here aren't nudged
    named = any(names_file(line, path, root, names) for line in file_lines) if path else True
    if verdict is Verdict.NEEDS_FILE_LINE and not named:
        if markers.hold("s2", MAX_FILE_HOLDS):
            log(f"PreToolUse: held {hook.tool} for the stage 2 (change-area) line")
            deny(FILE_LINE.replace("{file}", os.path.basename(path)))
    if verdict is not Verdict.MISSING or not hook.has_transcript:
        return

    count = markers.hold("held", MAX_HOLDS)
    if not count:
        return
    log(f"PreToolUse: held {hook.tool} until a verdict line exists (hold {count})")
    what = "this edit" if path else "spawning a subagent"
    reason = NO_LINE if ran else NOT_RUN.replace("{what}", what).replace("{hint}", HINT)
    if not path:
        reason += " Tell the subagent the effort level in its prompt, so the delegated work follows it."
    deny(reason)


def on_printed(hook):
    if not re.search(r"printf.*LinearB", str(hook.tool_input.get("command") or ""), re.S):
        return
    # The printed line, not the shell source, so quoting (an apostrophe) can't cut it short.
    for line in hook.tool_output.split("\n"):
        if SHOWN.match(line):
            print(json.dumps({"systemMessage": line}))
            log("PostToolUse: showed the verdict line to the user")
            return


def main():
    org_settings.refresh()
    if not org_settings.effort_optimization():
        return
    hook = Hook()
    if not hooklib.state_dir():
        return
    if hooklib.in_holdout(hook.session_id):  # an untreated control: no note, no hold
        if hook.event == HookEvent.PROMPT:
            log("UserPromptSubmit: skip: baseline (holdout) session, no nudge")
        return
    if hook.event == HookEvent.PROMPT:
        on_prompt(hook)
    elif hook.event == HookEvent.POST_TOOL:
        on_printed(hook)
    elif hook.event == HookEvent.PRE_TOOL and hook.tool in READ_TOOLS:
        on_read(hook)
    elif hook.event == HookEvent.PRE_TOOL:
        on_work(hook)


if __name__ == "__main__":
    hooklib.run(main)
