#!/usr/bin/env python3
"""Kiro logs no diff for files a shell command edits: git counts the tree before and after each one.

Usage: shell_edits.py mark <state> <cwd> <command> | settle <state>
mark saves the tree before a shell command runs (<state>.pending), settling the last one first;
settle appends the last command's line changes to <state>.jsonl, which kiro_transcript.py reads.
Counts only (no file contents are kept). Always exits 0.
"""
import json
import os
import subprocess
import sys

MAX_UNTRACKED = 500
MAX_BYTES = 1 << 20  # larger untracked files are data, not code being written


def _git(cwd, *args):
    out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=3)
    return out.stdout if out.returncode == 0 else ""


def _tree(root):
    """path -> [lines added, lines deleted] against HEAD, untracked files counted as added."""
    counts = {}
    for line in _git(root, "diff", "--numstat", "HEAD").splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            counts[parts[2]] = [int(parts[0]), int(parts[1])]
    for path in _git(root, "ls-files", "-o", "--exclude-standard").splitlines()[:MAX_UNTRACKED]:
        try:
            full = os.path.join(root, path)
            if os.path.getsize(full) <= MAX_BYTES:
                with open(full, "rb") as f:
                    data = f.read()
                counts[path] = [data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0), 0]
        except OSError:
            pass
    return counts


def settle(state):
    pending = state + ".pending"
    try:
        with open(pending) as f:
            before = json.load(f)
        os.unlink(pending)
        root, command, old = before["root"], before["command"], before["tree"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    files = []
    for path, (added, deleted) in _tree(root).items():
        a0, d0 = old.get(path, [0, 0])
        a, d = max(0, added - a0), max(0, deleted - d0)
        if a or d:
            files.append({"filePath": os.path.join(root, path), "added": a, "deleted": d})
    with open(state + ".jsonl", "a") as f:  # one line per command, edits or not, so each finds its own
        f.write(json.dumps({"command": command, "files": files}) + "\n")


def mark(state, cwd, command):
    settle(state)
    root = _git(cwd, "rev-parse", "--show-toplevel").strip()
    if not root:
        return
    with open(state + ".pending", "w") as f:
        json.dump({"root": root, "command": command, "tree": _tree(root)}, f)


def main(argv):
    os.umask(0o077)
    try:
        if argv[1:2] == ["settle"] and len(argv) == 3:
            settle(argv[2])
        elif argv[1:2] == ["mark"] and len(argv) == 5:
            mark(argv[2], argv[3], argv[4])
    except (OSError, subprocess.SubprocessError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
