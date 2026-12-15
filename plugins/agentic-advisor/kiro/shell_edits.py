#!/usr/bin/env python3
"""Kiro logs no diff for files a shell command edits: compare the repo's files before and after it.

Usage: shell_edits.py mark|settle <state>   (the Kiro hook payload on stdin)
mark snapshots the repo before a shell command; settle, right after it, writes its line counts to
<state>.<time>.<command hash>.json, which kiro_transcript.py reads. The snapshot is a git tree built in
<state>.d (a private index and object folder, deleted by settle), so the repo's own .git is never written.
Always exits 0.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python3 -I leaves it out
sys.dont_write_bytecode = True
from kiro_transcript import command_hash  # noqa: E402

BUDGET_S = 2  # for all of one run's git calls; a repo that needs more is skipped for the session
LEADING_CD = re.compile(r"^\s*cd\s+(\S+)\s*(?:&&|;|\n)")
# No hooks, file watcher or LFS: a snapshot must not run or write anything of the repo's
GIT = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "filter.lfs.clean=",
       "-c", "filter.lfs.process=", "-c", "filter.lfs.required=false"]  # fmt: skip


class Repo:
    def __init__(self, cwd, work):
        self.deadline = time.monotonic() + BUDGET_S
        self.root, self.env, self.work = cwd, None, work
        self.root = self.git("rev-parse", "--show-toplevel").strip("\n")
        paths = self.git("rev-parse", "--git-path", "index", "--git-path", "objects").splitlines()
        self.index, objects = (os.path.join(self.root, p) for p in paths)
        self.env = {
            **os.environ,
            "GIT_INDEX_FILE": os.path.join(work, "index"),
            "GIT_OBJECT_DIRECTORY": os.path.join(work, "objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects,
        }

    def git(self, *args, check=True):
        left = max(0.01, self.deadline - time.monotonic())
        out = subprocess.run([*GIT, "-C", self.root, *args], capture_output=True, env=self.env, timeout=left, check=check)
        return os.fsdecode(out.stdout)

    def tree(self):
        """The id of a tree holding every file as it is now, ignored ones left out."""
        if os.path.exists(self.index):  # its file stats (and own mtime) spare git from reading unchanged files
            shutil.copy2(self.index, self.env["GIT_INDEX_FILE"])
        self.git("add", "-A", "--ignore-errors", check=False)
        return self.git("write-tree", "--missing-ok").strip()


def _command(payload):
    """The command's hash and the folder it works in."""
    inp = payload.get("tool_input") or {}
    command = str(inp.get("command") or "")
    cwd = os.path.join(payload.get("cwd") or ".", inp.get("cwd") or "")
    cd = LEADING_CD.match(command)
    if cd:
        cwd = os.path.join(cwd, os.path.expanduser(cd.group(1).strip("'\"")))
    return command_hash(command), cwd


def mark(state, payload):
    work = state + ".d"
    os.makedirs(os.path.join(work, "objects"), mode=0o700)
    key, cwd = _command(payload)
    repo = Repo(cwd, work)
    with open(state + ".pending", "w") as f:
        json.dump({"key": key, "cwd": cwd, "tree": repo.tree()}, f)


def settle(state, payload):
    with open(state + ".pending") as f:
        before = json.load(f)
    if before["key"] != _command(payload)[0]:
        return
    repo = Repo(before["cwd"], state + ".d")
    diff = repo.git("diff", "--numstat", "-z", "--no-renames", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all",
                    before["tree"], repo.tree())  # fmt: skip
    files = []
    for line in diff.split("\0"):
        added, _, rest = line.partition("\t")
        deleted, _, path = rest.partition("\t")
        if added.isdigit() and deleted.isdigit():  # "-" for a binary file
            files.append({"filePath": os.path.join(repo.root, path), "added": int(added), "deleted": int(deleted)})
    if files:
        out = f"{state}.{time.time_ns()}.{before['key']}.json"
        with open(out + ".tmp", "w") as f:
            json.dump(files, f)
        os.replace(out + ".tmp", out)


def clear(state):
    shutil.rmtree(state + ".d", ignore_errors=True)
    try:
        os.unlink(state + ".pending")
    except OSError:
        pass


def main(argv):
    if len(argv) != 3 or argv[1] not in ("mark", "settle"):
        return 0
    os.umask(0o077)
    action, state = argv[1:]
    if action == "mark":  # one left by a command that never ran or was interrupted
        clear(state)
    try:
        payload = json.load(sys.stdin)
        if not os.path.exists(state + ".off"):
            (mark if action == "mark" else settle)(state, payload)
        ok = action == "mark"
    except subprocess.TimeoutExpired:
        ok = False
        open(state + ".off", "w").close()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        ok = False
    if not ok:
        clear(state)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
