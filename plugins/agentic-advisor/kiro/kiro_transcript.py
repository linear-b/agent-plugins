"""Kiro CLI (V3) or IDE session -> Claude Code transcript, so this plugin's Claude scripts read it unchanged.
Kiro hooks pass no transcript; its session folder has messages.jsonl plus before/after file snapshots.

Usage: kiro_transcript.py <messages.jsonl> <out.jsonl> [--patches]
--patches adds each applied edit's line diff (from Kiro's snapshots), which coding activity counts.
Each run converts only the session lines added since the last one and appends them, so a reader that
resumes by byte offset (coding_activity.py) never sees earlier records change.
"""

import contextlib
import difflib
import fcntl
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import unquote, urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "hooks"))
from shell_command import ShellCommand  # noqa: E402
from transcript import REJECTED as REJECTIONS  # noqa: E402

# Kiro tool name -> the Claude one the scripts check; others are dropped.
TOOLS = {
    "read_file": "Read",
    "fs_read": "Read",
    "grep_search": "Grep",
    "grep": "Grep",
    "file_search": "Glob",
    "glob": "Glob",
    "list_directory": "Glob",
    "execute_bash": "Bash",
    "execute_pwsh": "Bash",
    "shell": "Bash",
    "str_replace": "Edit",
    "fs_append": "Edit",
    "fs_write": "Write",
    "write_file": "Write",
    "invoke_sub_agent": "Agent",
    "use_subagent": "Agent",
    "subagent": "Agent",
    "load_resource": "Skill",
    "disclose_context": "Skill",
}
REJECT = ("reject", "always-reject")
HOOK_DENIED = "intercepted by PreToolUse hooks"
REJECTED = REJECTIONS[0]  # as Claude Code words it
PR_URL = re.compile(r"^https?://\S+/pull/\d+\s*$", re.M)  # alone on its line, as `gh pr create` prints it
PR_EXISTS = re.compile(r"a pull request for branch .* already exists")
# No PR, or another command that can print a PR's URL alone on its line.
NOT_OPENED = re.compile(r"\sgh\s+pr\s+(?:view|list)\b[^;&|\n]*\s(?:-q|--jq|-t|--template)\b|\s--dry-run\b")


def _mcp_servers(lines):
    """MCP call id -> its server's name, which Kiro logs with the result."""
    out = {}
    for raw in lines:
        try:
            p = json.loads(raw)["payload"]
            if p.get("type") == "tool_result" and p["_meta"]["kiro"].get("serverName"):
                out[p.get("toolCallId")] = p["_meta"]["kiro"]["serverName"]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def _tool(payload, args, servers):
    """The tool a call is for. The CLI calls MCP tools through `tool_call` and the IDE by one name; both become
    Claude's mcp__<server>__<tool>. `load_resource` loads skills, but also MCP tools before their first call."""
    name, id_ = payload.get("toolName") or "", str(args.get("tool_id") or args.get("id") or "")
    if name == "tool_call" and id_.startswith("tool::") and id_.count("::") > 1:  # tool::<server>::<tool>
        return "mcp__" + id_[len("tool::") :].replace("::", "__")
    if name.startswith("mcp_"):  # mcp_<server>_<tool>: without a result, only the server's first word is certain
        server = servers.get(payload.get("toolCallId")) or name[len("mcp_") :].split("_")[0]
        return f"mcp__{server}__{name}"
    if name == "load_resource" and "::" in id_ and not id_.startswith("skill::"):
        return "tool_load"
    return name


def _input(name, args):
    if name == "Skill":
        rid = str(args.get("id") or "")
        return {"skill": args.get("name") or (rid[len("skill::") :] if rid.startswith("skill::") else rid)}
    if name == "Bash":
        return {"command": args.get("command") or "", "cwd": args.get("cwd") or ""}
    if name == "Agent" or name not in TOOLS.values():
        return {}
    return {"file_path": args.get("path") or args.get("file_path") or ""}


def _snapshot_path(session_dir, uri, roots=()):
    """kiro-snapshot-v2://<session>:<id>/?originalPath=<path> -> where Kiro keeps that copy."""
    if not uri:
        return None
    u = urlsplit(uri)
    snap = u.netloc.rsplit(":", 1)[-1]
    rel = ""
    for part in unquote(u.query).split("&"):
        if part.startswith("originalPath="):
            rel = unquote(part[len("originalPath=") :])
    # The IDE can give the full path: its copy is stored under the one inside the workspace.
    rel = next((rel[len(r) + 1 :] for r in roots if rel.startswith(r + "/")), rel)
    if not snap or not rel or os.path.isabs(rel) or ".." in rel.split("/") or "/" in snap or snap == "..":
        return None
    return os.path.join(session_dir, "snapshots", snap, rel)


def _snapshot(session_dir, uri, missing=None, roots=()):
    """That copy's lines (`missing` if absent)."""
    path = _snapshot_path(session_dir, uri, roots)
    if not path:
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return missing
    except OSError:
        return None


def _checkpoint(payload):
    return (((payload.get("_meta") or {}).get("kiro") or {}).get("checkpoint")) or {}


def _next_originals(lines):
    """Edits Kiro ran together on one file share its final copy -> {an edit's id: the next one's "before" copy}."""
    last, out = {}, {}
    for raw in lines:
        try:
            p = json.loads(raw)["payload"]
            cp = _checkpoint(p) if p.get("type") == "tool_result" and p.get("success") else {}
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if cp.get("modified"):  # no "original": the edit created the file
            if cp.get("original") and cp["modified"] in last:
                out[last[cp["modified"]]] = cp["original"]
            last[cp["modified"]] = p.get("toolCallId")
    return out


def _new_text(args):
    return str(args.get("newStr") or args.get("text") or args.get("content") or "")


def _patch(session_dir, cp, args, roots=()):
    """The edit's +/- lines: Kiro's before/after snapshots, else the edit's own old/new text."""
    before = after = None
    if cp.get("original") != cp.get("modified"):  # a whole-file write can record one copy for both
        # No "before" copy: the edit created the file. No "after" copy: fall back to the edit's text.
        before, after = _snapshot(session_dir, cp.get("original"), [], roots), _snapshot(session_dir, cp.get("modified"), None, roots)
    if before is None or after is None:
        before = str(args.get("oldStr") or "").splitlines()
        after = _new_text(args).splitlines()
    diff = list(difflib.unified_diff(before, after, lineterm="", n=0))[2:]  # [2:] drops the ---/+++ file headers
    return [l for l in diff if l[:1] in "+-"]


def _user_changed(session_dir, cp, args, roots=(), whole=False):
    """Whether the file differs from what the agent proposed. Kiro has no flag for it, but it copies a reviewed file
    when the user accepts it, with whatever they changed. Unknown counts as no. `whole`: it wrote the whole file."""
    after, new = _snapshot(session_dir, cp.get("modified"), None, roots), _new_text(args).replace("\r\n", "\n")
    if after is None:
        return False
    if whole:
        return after != new.splitlines()
    before = _snapshot(session_dir, cp["original"], [], roots) if cp.get("original") else []  # []: a new file
    if before is None:
        return False
    text, old = "".join(line + "\n" for line in before), args.get("oldStr")
    if old:
        old = str(old).replace("\r\n", "\n")
        count = -1 if args.get("replace_all") else 1
        # The copy's lines don't say whether the file ended with a line break, so try both.
        proposed = [t.replace(old, new, count) for t in (text, text[:-1]) if old in t]
        if not proposed:
            return False
    else:  # an append, with or without a line break before it
        proposed = [text + new, text[:-1] + new]
    return after not in [p.splitlines() for p in proposed]


def _before_edit(session_dir, cp, at, roots=()):
    """Whether a shell command that ended at `at` ran before the edit: Kiro copies the file when the edit is proposed,
    but logs the edit only after the review. Unknown counts as no."""
    path = _snapshot_path(session_dir, cp.get("original"), roots)
    try:
        return bool(path) and cp["original"] != cp.get("modified") and os.stat(path).st_mtime_ns > at
    except OSError:
        return False


def _opened_pr(command, output):
    """`gh pr create` prints the new PR's URL; when there already is one, it says so and prints that one's.
    The IDE can log a failed command as a success, so the output decides. Unclear counts as no."""
    code = ShellCommand(command).code
    if not ShellCommand.PR_CREATE.search(code) or NOT_OPENED.search(" " + code):
        return False
    return bool(PR_URL.search(output)) and not PR_EXISTS.search(output)


def _branch(cwd):
    try:
        out = subprocess.run(["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() != "HEAD" else ""


def command_hash(command):
    return hashlib.sha256(command.encode("utf-8", "replace")).hexdigest()[:16]


def _shell_edits(prefix, command, used):
    """The line changes shell_edits.py counted for this command's earliest unread run, as a Claude diff, and its time.
    Its file is added to `used`, to delete once this run is saved."""
    for path in sorted(glob.glob(f"{glob.escape(prefix)}.*.{command_hash(command)}.json")):
        if path in used:
            continue
        used.append(path)
        try:
            with open(path) as f:
                files = json.load(f)
            at = int(path[len(prefix) + 1 :].split(".")[0])
            return [{"filePath": e["filePath"], "hunks": [{"lines": ["+"] * e["added"] + ["-"] * e["deleted"]}]} for e in files], at
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return [], 0


def convert(lines, session_dir, cwd, session_id, patches, calls, done, branch="", sidechain=False, after="", shell="", used=None, roots=(), reviewed=None, rewritten=None):
    """Kiro records -> Claude records. `calls` and `done` carry tool calls across runs (updated in place).
    `sidechain` marks a subagent's records, as Claude Code does, so they count edits but not turns or time.
    `after` skips records up to that timestamp (already written before Kiro rewrote the file).
    `shell`: the path prefix of shell_edits.py's line counts; the ones read are added to `used`.
    `roots`: the workspace folders.
    `reviewed`: the edits the user reviewed at the end of a turn (the IDE's Supervised mode), updated in place.
    `rewritten`: the files a shell command changed this turn -> when, updated in place. Reviewed edits settle within their turn."""
    used = [] if used is None else used
    reviewed = set() if reviewed is None else reviewed
    rewritten = {} if rewritten is None else rewritten
    following = _next_originals(lines) if patches else {}
    servers = _mcp_servers(lines) if patches else {}
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        p = rec.get("payload") if isinstance(rec, dict) else None
        if not isinstance(p, dict) or (after and str(rec.get("timestamp") or "") <= after):
            continue
        base = {"timestamp": rec.get("timestamp"), "cwd": cwd, "sessionId": session_id}
        if branch:
            base["gitBranch"] = branch
        if sidechain:
            base["isSidechain"] = True
        kind = p.get("type")
        if kind == "turn_end" and not sidechain:
            rewritten.clear()
        if kind == "user" and isinstance(p.get("content"), str):
            yield {**base, "type": "user", "message": {"role": "user", "content": p["content"]}}
        elif kind == "assistant" and p.get("operationType") == "Say":
            text = {"type": "text", "text": str(p.get("content") or "")}
            yield {**base, "type": "assistant", "message": {"role": "assistant", "content": [text]}}
        elif kind == "tool_call":
            # The reporting copy keeps every tool (coding activity counts them all); the hold needs only mapped ones.
            args = p.get("args") if isinstance(p.get("args"), dict) else {}
            tid, tool = p.get("toolCallId"), _tool(p, args, servers)
            name = TOOLS.get(tool) or (patches and tool)
            if not name or not tid or tid in calls:
                continue
            calls[tid] = [name, args, p.get("status")]
            use = {"type": "tool_use", "id": tid, "name": name, "input": _input(name, args)}
            yield {**base, "type": "assistant", "message": {"role": "assistant", "content": [use]}}
        elif kind == "sub_agent_start" and p.get("subSessionId"):
            # Kiro logs a subagent spawn as this record, not as a tool call.
            use = {"type": "tool_use", "id": p["subSessionId"], "name": "Agent", "input": {}}
            yield {**base, "type": "assistant", "message": {"role": "assistant", "content": [use]}}
        elif kind == "pending_interaction":
            meta = (p.get("_meta") or {}).get("kiro") or {}
            if meta.get("type") == "turn_approval":
                reviewed.update(f.get("toolCallId") for f in meta.get("files") or [] if isinstance(f, dict))
        elif kind in ("interaction_resolved", "tool_result"):
            tid = p.get("toolCallId")
            if tid not in calls or tid in done:
                continue
            if kind == "interaction_resolved":
                if p.get("selectedOption") not in REJECT:
                    continue
                ok, text = False, REJECTED
            else:
                text = p.get("content") if isinstance(p.get("content"), str) else ""
                ok = bool(p.get("success"))
                if not ok and tid in reviewed:
                    text = REJECTED  # Kiro put the file back and logs a failed edit
                elif HOOK_DENIED in text or (not ok and "denied" in calls[tid][2:]):  # the IDE gives no reason
                    text = f"PreToolUse:{calls[tid][0]} hook error: {text}"  # as Claude Code words it
            done[tid] = 1
            result = {"type": "tool_result", "tool_use_id": tid, "content": "" if ok else text, "is_error": not ok}
            out = {**base, "type": "user", "message": {"role": "user", "content": [result]}}
            name, args = calls[tid][:2]
            if shell and name == "Bash":  # a failed command may have edited files too
                files, at = _shell_edits(shell, str(args.get("command") or ""), used)
                rewritten.update((os.path.realpath(f["filePath"]), at) for f in files)
                if files:
                    out["toolUseResult"] = {"bashEditDiff": {"files": files}}
            if ok and patches and name == "Bash" and _opened_pr(str(args.get("command") or ""), text):
                out.setdefault("toolUseResult", {})["gitOperation"] = {"pr": {"action": "created"}}
            path = p.get("filePath") or args.get("path") or args.get("file_path")  # the IDE's result has no filePath
            if ok and patches and name in ("Edit", "Write") and path:
                cp = _checkpoint(p)
                alone = {**cp, "modified": following.get(tid) or cp.get("modified")}  # without the edits run with it
                one_copy = cp.get("original") == cp.get("modified")  # a whole-file write can have one for both
                out["toolUseResult"] = {
                    "filePath": path,
                    "structuredPatch": [{"lines": _patch(session_dir, cp if one_copy else alone, args, roots)}],
                }
                at = rewritten.get(os.path.realpath(os.path.join(cwd, path)))
                known = name == "Write" or not one_copy
                if tid in reviewed and known and (at is None or _before_edit(session_dir, cp, at, roots)):
                    out["toolUseResult"]["userModified"] = _user_changed(session_dir, alone, args, roots, name == "Write")
            yield out
        elif kind == "turn_end" and p.get("stopReason") == "cancelled":
            stop = [{"type": "text", "text": "[Request interrupted by user]"}]
            yield {**base, "type": "user", "message": {"role": "user", "content": stop}}


MAX_CARRIED = 500  # tool calls remembered across runs; one still open after that many is dropped
LOCK_TRIES = 30  # x 0.1s waiting for a parallel hook converting the same session


def _sources(session_dir):
    """The main session file, then each subagent's (Kiro keeps them in sub-executions/)."""
    subs = os.path.join(session_dir, "sub-executions")
    try:
        names = sorted(f for f in os.listdir(subs) if f.endswith(".jsonl"))
    except OSError:
        names = []
    return ["messages.jsonl"] + [os.path.join("sub-executions", n) for n in names]


def edit_ends(source):
    """([(path, time)] of each edit that ended, well or not, in the main session and its subagents; the last turn's end)."""
    paths, ends, turn_end, folder = {}, {}, "", os.path.dirname(source)
    for name in _sources(folder):
        for raw in _new_lines(os.path.join(folder, name), 0)[0]:
            try:
                rec = json.loads(raw)
                p = rec["payload"]
                kind, tid, args = p.get("type"), p.get("toolCallId"), p.get("args")
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if kind == "tool_call" and TOOLS.get(p.get("toolName")) in ("Edit", "Write") and isinstance(args, dict):
                paths[tid] = str(args.get("path") or args.get("file_path") or "")
            elif kind == "tool_result" or (kind == "interaction_resolved" and p.get("selectedOption") in REJECT):
                ends[tid] = rec.get("timestamp")
            elif kind == "turn_end" and name == "messages.jsonl":
                turn_end = rec.get("timestamp") or turn_end
    return [(paths[tid], at) for tid, at in ends.items() if paths.get(tid)], turn_end


def _load_state(path, out, session_dir):
    try:
        with open(path) as f:
            st = json.load(f)
        offsets, last = dict(st["offsets"]), dict(st.get("last") or {})
        if os.path.getsize(out) >= st["size"]:
            os.truncate(out, st["size"])  # drop a chunk whose run died before saving its state
            # Kiro rewrote a file shorter: read it again from the start, skipping what was already written,
            # so the output stays append-only for the reader that resumes by byte offset.
            for n, o in offsets.items():
                if os.path.exists(os.path.join(session_dir, n)) and os.path.getsize(os.path.join(session_dir, n)) < o:
                    offsets[n] = 0
            return offsets, dict(st["calls"]), dict(st["done"]), last, set(st.get("reviewed") or []), dict(st.get("rewritten") or {})
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}, {}, {}, {}, set(), {}  # no state, or our own output was cut: rebuild from the start


def _new_lines(path, offset):
    """Complete lines from offset on -> (lines, new offset). Kiro may be mid-write on the last one."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    end = data.rfind(b"\n") + 1
    return data[:end].decode("utf-8", "replace").split("\n")[:-1], offset + end


def main(argv):
    if len(argv) < 3:
        return 1
    src, out, patches = argv[1], argv[2], "--patches" in argv[3:]
    session_dir = os.path.dirname(src)
    if not os.path.isfile(src):
        return 1
    try:
        with open(os.path.join(session_dir, "session.json")) as f:
            info = json.load(f)
    except (OSError, ValueError):
        info = {}
    folders = (info.get("workspacePaths") or info.get("rootPaths") or [""]) if isinstance(info, dict) else [""]
    cwd, roots = folders[0], [str(f).rstrip("/") for f in folders if f]
    with open(out + ".lock", "a") as lock:
        for _ in range(LOCK_TRIES):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(0.1)
        else:
            return 0  # a parallel hook is converting; its output is current enough
        offsets, calls, done, last, reviewed, rewritten = _load_state(out + ".state", out, session_dir)
        fresh = not offsets
        branch = _branch(cwd) if patches and cwd else ""  # coding activity tags the branch and its ticket
        shell = out[: -len(".full.jsonl")] + ".shell" if patches and out.endswith(".full.jsonl") else ""
        chunk, used = [], []
        for name in _sources(session_dir):
            start = offsets.get(name, 0)
            lines, offsets[name] = _new_lines(os.path.join(session_dir, name), start)
            records = convert(lines, session_dir, cwd, os.path.basename(session_dir), patches, calls, done,
                              branch, sidechain=name != "messages.jsonl", after=last.get(name, "") if start == 0 else "",
                              shell=shell, used=used, roots=roots, reviewed=reviewed, rewritten=rewritten)
            for raw in reversed(lines):  # newest timestamp read from this file, for a later rewrite
                try:
                    last[name] = max(last.get(name, ""), str(json.loads(raw).get("timestamp") or ""))
                    break
                except (ValueError, AttributeError):
                    continue
            chunk.extend(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in records)
        with open(out, "w" if fresh else "a", encoding="utf-8") as f:
            f.write("".join(chunk))
        state = {
            "offsets": offsets,
            "size": os.path.getsize(out),
            "calls": dict(list(calls.items())[-MAX_CARRIED:]),
            "done": dict(list(done.items())[-MAX_CARRIED:]),
            "last": last,
            "reviewed": [t for t in reviewed if t not in done],  # not logged yet
            "rewritten": rewritten,
        }
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(out) or ".", prefix=".t.")
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        os.replace(tmp, out + ".state")
        for path in used:  # only now: a run that dies before this reads them again
            with contextlib.suppress(OSError):
                os.unlink(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
