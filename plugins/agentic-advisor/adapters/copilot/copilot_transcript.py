"""Copilot session (events.jsonl) -> Claude Code transcript, so this plugin's Claude scripts read it unchanged.

Each run converts only the lines added since the last one and appends them, so a reader that resumes by byte offset
(coding_activity.py) never sees earlier records change. Copilot CLI and VS Code's Copilot agent write the same file.
"""

import contextlib
import fcntl
import json
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "..", "hooks"), os.path.join(HERE, "..", "common")]
from hooklib import as_dict  # noqa: E402
from session_log import LOCK_TRIES, MAX_CARRIED, new_lines, opened_pr, shell_diff  # noqa: E402
from transcript import INTERRUPTED, REJECTED  # noqa: E402

# Copilot's tool names, its own and the Claude ones it gives hooks -> Claude's.
TOOLS = {
    "view": "Read",
    "grep": "Grep",
    "rg": "Grep",
    "glob": "Glob",
    "bash": "Bash",
    "powershell": "Bash",
    "edit": "Edit",
    "apply_patch": "Edit",
    "str_replace_editor": "Edit",
    "create": "Write",
    "task": "Agent",
    "skill": "Skill",
    **{name: name for name in ("Read", "Grep", "Glob", "Bash", "Edit", "Write", "Agent", "Skill")},
}
PATCHED = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$", re.M)  # GPT models edit with a patch, as text
HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
STOPPED = ("user_initiated", "user_abort", "remote_command")  # not a credit limit


def in_folder(folder, path):
    """GPT models name files relative to the session's folder; the hooks run in another one."""
    return os.path.join(folder, str(path)) if path else ""


def files_of(args, folder=""):
    """The files a call names: one, or each of a patch's."""
    named = PATCHED.findall(args) if isinstance(args, str) else [as_dict(args).get("path")]
    return [in_folder(folder, path) for path in named if path]


def tool_input(name, args, folder=""):
    """The call's arguments under Claude's names. args: a dict, or apply_patch's text."""
    if name in ("Read", "Edit", "Write"):
        return {"file_path": next(iter(files_of(args, folder)), "")}
    args = as_dict(args)
    if name == "Bash":
        return {"command": str(args.get("command") or "")}
    if name == "Skill":
        return {"skill": str(args.get("skill") or "")}
    return {}


def _tool(data):
    """Claude's name for the called tool; Copilot's other tools as WebFetch for web_fetch."""
    if data.get("mcpServerName"):
        return f"mcp__{data['mcpServerName']}__{data.get('mcpToolName')}"
    name = str(data.get("toolName") or "")
    return TOOLS.get(name) or "".join(word[:1].upper() + word[1:] for word in name.split("_"))


def _diffs(text):
    """A git diff's files -> [(path, its +/- lines)]. By the hunks' line counts: a removed "-- x" reads like a header."""
    found, old, new = [], 0, 0
    for line in text.split("\n"):
        hunk = HUNK.match(line)
        if old > 0 or new > 0:
            old -= line[:1] != "+"
            new -= line[:1] != "-"
            if line[:1] in ("+", "-"):
                found[-1][1].append(line)
        elif line.startswith("--- a/"):
            found.append(["/" + line[len("--- a/") :].lstrip("/"), []])
        elif line.startswith("+++ b/") and found and line != "+++ b/dev/null":
            found[-1][0] = "/" + line[len("+++ b/") :].lstrip("/")
        elif hunk and found:
            old, new = (int(n) if n else 1 for n in hunk.groups())
    return found


def _error(name, error):
    """A failed call's text, as Claude Code words it."""
    text = str(error.get("message") or "")
    if error.get("code") == "rejected":
        return REJECTED[0]
    if error.get("code") == "denied":
        return f"PreToolUse:{name} hook error: {text}" if "preToolUse hook" in text else f"Permission to use {name}: {text}"
    return text


def _results(data, call, out, shell, used):
    """The records of a finished call: one, plus one for each further file a patch edited."""
    (name, args), result = call, as_dict(data.get("result"))
    code = as_dict(data.get("shellExecution")).get("exitCode")
    ok = bool(data.get("success"))
    text = f"exit code {code}" if code else ""
    if not ok:
        text = _error(name, as_dict(data.get("error")))
    block = {"type": "tool_result", "tool_use_id": data.get("toolCallId"), "content": text, "is_error": not ok or bool(code)}
    edits = [{}]
    if ok and name == "Write" and isinstance(args, dict):
        edits = [{"type": "create", "filePath": in_folder(out["cwd"], args.get("path")), "content": str(args.get("file_text") or "")}]
    elif ok and name in ("Edit", "Write"):
        diffs = _diffs(str(result.get("detailedContent") or ""))
        edits = [{"filePath": path, "structuredPatch": [{"lines": lines}]} for path, lines in diffs] or [{}]
    elif name == "Bash":
        command = tool_input(name, args)["command"]
        files = shell_diff(shell, command, used)[0]  # a failed command may have edited files too
        if files:
            edits[0]["bashEditDiff"] = {"files": files}
        if ok and opened_pr(command, str(result.get("content") or "")):
            edits[0]["gitOperation"] = {"pr": {"action": "created"}}
    for i, edit in enumerate(edits):
        if i:
            edit["sameCall"] = True  # one call: its edit is counted once
        yield {**out, "type": "user", "message": {"role": "user", "content": [] if i else [block]}, "toolUseResult": edit}


def convert(lines, state, session_id, shell="", used=None):
    """Copilot events -> Claude records. `state` carries the folder, branch, effort and open calls across runs."""
    used, calls = [] if used is None else used, state["calls"]
    for raw in lines:
        try:
            event = as_dict(json.loads(raw))
        except ValueError:
            continue
        kind, data, agent = event.get("type"), as_dict(event.get("data")), event.get("agentId")
        if kind in ("session.start", "session.resume", "session.context_changed") and not agent:
            at = data if kind == "session.context_changed" else as_dict(data.get("context"))
            state["cwd"], state["branch"] = str(at.get("cwd") or state["cwd"]), str(at.get("branch") or "")
        if kind in ("session.start", "session.resume", "session.model_change") and not agent:
            state["effort"] = str(data.get("reasoningEffort") or "")
        out = {"timestamp": event.get("timestamp"), "cwd": state["cwd"], "sessionId": session_id}
        if state["branch"]:
            out["gitBranch"] = state["branch"]
        if agent:  # a subagent's: counts edits and tokens, not turns or time
            out["isSidechain"] = True

        def says(role, content, **more):
            return {**out, "type": role, "message": {"role": role, "content": content, **more}}

        if kind in ("skill.invoked", "skill.invoked_ref") and data.get("trigger") == "user-invoked":
            state["typed"] = str(data.get("name") or "")  # logged just before the typed message; _ref from its second use on
        elif kind == "user.message":
            if data.get("source") or data.get("isAutopilotContinuation"):
                continue  # not typed: a skill's text, a memory, a subagent's task, autopilot going on
            typed, state["typed"] = state["typed"], ""
            text = str(data.get("content") or "")
            if typed:  # as Claude Code logs a typed skill
                text = f"<command-message>{typed}</command-message>\n<command-name>/{typed}</command-name>"
            yield says("user", text)
        elif kind == "assistant.message" and data.get("content"):
            yield says("assistant", [{"type": "text", "text": str(data["content"])}])
        elif kind == "session.usage_record":
            usage = as_dict(data.get("usage"))
            read, write = (int(usage.get(k) or 0) for k in ("cacheReadTokens", "cacheWriteTokens"))
            counts = {
                "input_tokens": max(0, int(usage.get("inputTokens") or 0) - read - write),  # Copilot's include the cached
                "output_tokens": int(usage.get("outputTokens") or 0),
                "cache_read_input_tokens": read,
                "cache_creation_input_tokens": write,
            }
            yield says("assistant", [], id=event.get("id"), model=str(usage.get("model") or ""), usage=counts)
        elif kind == "tool.execution_start" and data.get("toolCallId"):
            name, args = _tool(data), data.get("arguments")
            calls[data["toolCallId"]] = [name, args if name in ("Bash", "Edit", "Write") else {}]
            shown = tool_input(name, args, state["cwd"])
            if name == "Bash":  # GPT models write printf's \n as a line break, which would hide the verdict line
                shown["command"] = re.sub(r"(printf\s+(['\"])%s)\n\2", r"\1\\n\2", shown["command"])
            use = {"type": "tool_use", "id": data["toolCallId"], "name": name, "input": shown}
            yield says("assistant", [use])
        elif kind == "tool.execution_complete" and data.get("toolCallId") in calls:
            yield from _results(data, calls.pop(data["toolCallId"]), out, shell, used)
        elif kind == "abort" and data.get("reason") in STOPPED:
            # Esc at an edit's approval logs no result for it.
            for id_ in [i for i, (name, _) in calls.items() if name in ("Edit", "Write")]:
                del calls[id_]
                yield says("user", [{"type": "tool_result", "tool_use_id": id_, "content": REJECTED[0], "is_error": True}])
            yield says("user", [{"type": "text", "text": f"{INTERRUPTED}]"}])
        elif kind == "session.compaction_complete" and data.get("success"):
            yield {**out, "type": "system", "subtype": "compact_boundary"}


def edit_ends(source):
    """([(path, time)] of each edit that ended, the last turn's end), for ../common/shell_edits.py."""
    paths, ends, turn_end = {}, [], ""
    for raw in new_lines(source, 0)[0]:
        try:
            event = as_dict(json.loads(raw))
        except ValueError:
            continue
        kind, data = event.get("type"), as_dict(event.get("data"))
        if kind == "tool.execution_start" and _tool(data) in ("Edit", "Write"):
            paths[data.get("toolCallId")] = files_of(data.get("arguments"))
        elif kind == "tool.execution_complete" and data.get("toolCallId") in paths:
            ends += [(path, event.get("timestamp")) for path in paths[data["toolCallId"]]]
        elif kind == "abort":
            turn_end = event.get("timestamp") or turn_end
    return ends, turn_end


def _load(path, out):
    new = {"offset": 0, "size": 0, "calls": {}, "cwd": "", "branch": "", "effort": "", "typed": ""}
    try:
        with open(path, encoding="utf-8") as f:
            return {**new, **json.load(f)} if os.path.getsize(out) else new
    except (OSError, ValueError, TypeError):
        return new


def update(source, out):
    """Brings the copy at `out` up to date with the session at `source` -> the state (cwd, effort)."""
    with open(out + ".lock", "a") as lock:
        for _ in range(LOCK_TRIES):
            with contextlib.suppress(OSError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            time.sleep(0.1)
        else:
            return _load(out + ".state", out)  # a parallel hook is converting; its output is current enough
        state = _load(out + ".state", out)
        size, read = (os.path.getsize(p) if os.path.exists(p) else 0 for p in (out, source))
        if size < state["size"] or read < state["offset"]:  # cut, or the session was rewound
            state = _load("", out)
        lines, state["offset"] = new_lines(source, state["offset"])
        used = []
        session_id = os.path.basename(os.path.dirname(source))
        shell = out[: -len(".jsonl")] + ".shell"
        chunk = "".join(json.dumps(r) + "\n" for r in convert(lines, state, session_id, shell, used))
        with open(out, "r+" if state["size"] else "w", encoding="utf-8") as f:
            f.seek(state["size"])
            f.truncate()  # a chunk whose run died before saving its state
            f.write(chunk)
        state["size"] = os.path.getsize(out)
        state["calls"] = dict(list(state["calls"].items())[-MAX_CARRIED:])
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(out), prefix=".t.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, out + ".state")
        for path in used:  # only now: a run that dies before this reads them again
            with contextlib.suppress(OSError):
                os.unlink(path)
    return state
