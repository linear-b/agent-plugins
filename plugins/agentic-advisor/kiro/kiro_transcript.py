"""Kiro CLI (V3) session -> Claude Code transcript, so this plugin's Claude scripts read it unchanged.
Kiro hooks pass no transcript; its session folder has messages.jsonl plus before/after file snapshots.

Usage: kiro_transcript.py <messages.jsonl> <out.jsonl> [--patches]
--patches adds each applied edit's line diff (from Kiro's snapshots), which coding activity counts.
Output for a longer session only appends to the output for a shorter one, so a reader can resume by offset.
"""

import difflib
import json
import os
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit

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
    "use_subagent": "Agent",
    "subagent": "Agent",
    "load_resource": "Skill",
    "disclose_context": "Skill",
}
REJECT = ("reject", "always-reject")
HOOK_DENIED = "intercepted by PreToolUse hooks"


def _input(name, args):
    if name == "Skill":
        rid = str(args.get("id") or "")
        return {"skill": args.get("name") or (rid[len("skill::") :] if rid.startswith("skill::") else rid)}
    if name == "Bash":
        return {"command": args.get("command") or ""}
    if name == "Agent":
        return {}
    return {"file_path": args.get("path") or args.get("file_path") or ""}


def _snapshot(session_dir, uri):
    """kiro-snapshot-v2://<session>:<id>/?originalPath=<path> -> that file's lines ([] if it didn't exist)."""
    if not uri:
        return None
    u = urlsplit(uri)
    snap = u.netloc.rsplit(":", 1)[-1]
    rel = ""
    for part in unquote(u.query).split("&"):
        if part.startswith("originalPath="):
            rel = unquote(part[len("originalPath=") :])
    if not snap or not rel or os.path.isabs(rel) or ".." in rel.split("/") or "/" in snap or snap == "..":
        return None
    path = os.path.join(session_dir, "snapshots", snap, rel)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []  # no "before" copy: the edit created the file
    except OSError:
        return None


def _patch(session_dir, meta, args):
    """The edit's +/- lines: Kiro's before/after snapshots, else the edit's own old/new text."""
    cp = (((meta or {}).get("kiro") or {}).get("checkpoint")) or {}
    before = after = None
    if cp.get("original") != cp.get("modified"):  # a whole-file write can record one copy for both
        before, after = _snapshot(session_dir, cp.get("original")), _snapshot(session_dir, cp.get("modified"))
    if before is None or after is None:
        before = str(args.get("oldStr") or "").splitlines()
        after = str(args.get("newStr") or args.get("text") or args.get("content") or "").splitlines()
    return [l for l in difflib.unified_diff(before, after, lineterm="", n=0) if l[:1] in "+-" and l[:3] not in ("+++", "---")]


def _branch(cwd):
    try:
        out = subprocess.run(["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() != "HEAD" else ""


def convert(lines, session_dir, cwd, session_id, patches):
    calls, done = {}, set()
    branch = _branch(cwd) if patches and cwd else ""  # coding activity tags the branch and its ticket
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        p = rec.get("payload") if isinstance(rec, dict) else None
        if not isinstance(p, dict):
            continue
        base = {"timestamp": rec.get("timestamp"), "cwd": cwd, "sessionId": session_id}
        if branch:
            base["gitBranch"] = branch
        kind = p.get("type")
        if kind == "user" and isinstance(p.get("content"), str):
            yield {**base, "type": "user", "message": {"role": "user", "content": p["content"]}}
        elif kind == "assistant" and p.get("operationType") == "Say":
            text = {"type": "text", "text": str(p.get("content") or "")}
            yield {**base, "type": "assistant", "message": {"role": "assistant", "content": [text]}}
        elif kind == "tool_call":
            tid, name = p.get("toolCallId"), TOOLS.get(p.get("toolName") or "")
            if not name or not tid or tid in calls:
                continue
            args = p.get("args") if isinstance(p.get("args"), dict) else {}
            calls[tid] = (name, args)
            use = {"type": "tool_use", "id": tid, "name": name, "input": _input(name, args)}
            yield {**base, "type": "assistant", "message": {"role": "assistant", "content": [use]}}
        elif kind in ("interaction_resolved", "tool_result"):
            tid = p.get("toolCallId")
            if tid not in calls or tid in done:
                continue
            if kind == "interaction_resolved":
                if p.get("selectedOption") not in REJECT:
                    continue
                ok, text = False, "User rejected tool use"
            else:
                text = p.get("content") if isinstance(p.get("content"), str) else ""
                ok = bool(p.get("success"))
                if HOOK_DENIED in text:
                    text = "hook error: " + text
            done.add(tid)
            result = {"type": "tool_result", "tool_use_id": tid, "content": "" if ok else text, "is_error": not ok}
            out = {**base, "type": "user", "message": {"role": "user", "content": [result]}}
            name, args = calls[tid]
            if ok and patches and name in ("Edit", "Write") and p.get("filePath"):
                out["toolUseResult"] = {
                    "filePath": p["filePath"],
                    "structuredPatch": [{"lines": _patch(session_dir, p.get("_meta"), args)}],
                }
            yield out
        elif kind == "turn_end" and p.get("stopReason") == "cancelled":
            stop = [{"type": "text", "text": "[Request interrupted by user]"}]
            yield {**base, "type": "user", "message": {"role": "user", "content": stop}}


def main(argv):
    if len(argv) < 3:
        return 1
    src, out, patches = argv[1], argv[2], "--patches" in argv[3:]
    session_dir = os.path.dirname(src)
    try:
        with open(os.path.join(session_dir, "session.json")) as f:
            info = json.load(f)
    except (OSError, ValueError):
        info = {}
    cwd = ((info.get("workspacePaths") or info.get("rootPaths") or [""])[0]) if isinstance(info, dict) else ""
    try:
        with open(src, "rb") as f:
            data = f.read()
    except OSError:
        return 1
    # Complete lines only: Kiro may be mid-write on the last one.
    lines = data[: data.rfind(b"\n") + 1].decode("utf-8", "replace").split("\n")[:-1]
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(out) or ".", prefix=".t.")
    try:
        with os.fdopen(fd, "w") as f:
            for r in convert(lines, session_dir, cwd, os.path.basename(session_dir), patches):
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, out)
    except BaseException:
        os.unlink(tmp)
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
