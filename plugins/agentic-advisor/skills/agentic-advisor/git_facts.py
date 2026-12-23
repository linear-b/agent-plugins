"""Usage: git_facts.py <repo dir> <path>... (paths relative to the repo root)
Prints the "git" block of a grade request: per-file counts from local git, no names or emails. Stdlib only."""

import json
import os
import re
import subprocess
import sys
import time
from collections import Counter

YEAR, QUARTER = "--since=52 weeks ago", "--since=90 days ago"
FIX = r"--grep=(^|[^a-z]|bug|hot)(fix|revert|rollback)"


def git(root, *args, check=True):
    """What git prints. A failed read stops the script, so it's never taken for zero counts."""
    env = {**os.environ, "GIT_LITERAL_PATHSPECS": "1"}  # paths like app/[id]/page.tsx are names, not globs
    out = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, errors="replace", env=env)
    if check and out.returncode:
        sys.exit(f"git history read failed: {args[-1]}")
    return out.stdout if out.returncode == 0 else ""


def my_email(root):
    """The user's email mapped through .mailmap, as blame's are; "" without one."""
    email = "".join(git(root, "config", "user.email", check=False).split())
    if email == "noreply@anthropic.com":  # every Claude Code cloud session has it, whoever runs it
        email = os.environ.get("CLAUDE_CODE_USER_EMAIL") or ""
    name = git(root, "config", "user.name", check=False).strip()  # some .mailmap entries need the name too
    mapped = git(root, "check-mailmap", f"{name} <{email}>".strip(), check=False) if email else ""
    found = re.search(r"<(.*)>$", mapped.strip())
    return found.group(1).lower() if found else ""


def file_facts(root, path, me):
    def log(*args):
        return git(root, "log", "--follow", "--no-merges", *args, "--", path).splitlines()

    stats = [line.split("\t") for line in log(QUARTER, "--numstat", "--format=")]
    top = mine = last = None  # a file not in HEAD (new) has no owners, the user included
    if subprocess.run(["git", "-C", root, "cat-file", "-e", f"HEAD:{path}"], capture_output=True).returncode == 0:
        blame = git(root, "blame", "-w", "-M", "--line-porcelain", "HEAD", "--", path)
        authors = re.findall(r"^author-mail <(.*)>$", blame, re.M)
        lines = Counter(a.lower() for a in authors if "[bot]" not in a.lower())
        total = sum(lines.values())
        if total:
            top = round(max((n for a, n in lines.items() if a != me), default=0) / total, 3)
            mine = round(lines[me] / total, 3) if me else None
    if me:
        dates = [line.split(" ", 1) for line in log(YEAR, "--format=%ct %aE")]
        newest = next((int(when) for when, email in dates if email.lower() == me), None)
        last = None if newest is None else int(time.time() - newest) // 604800
    return {
        "path": path,
        "commits": len(log(YEAR, "--format=%H")),
        "deleted_90d": sum(int(s[1]) for s in stats if len(s) > 1 and s[1].isdigit()),
        "fix_commits_90d": len(log(QUARTER, "-i", "-E", FIX, "--format=%H")),
        "top_owner_share": top,
        "my_share": mine,
        "my_last_commit_weeks": last,
    }


def main(argv):
    if len(argv) < 2:
        sys.exit("usage: git_facts.py <repo dir> <path>...")
    root = git(argv[1], "rev-parse", "--show-toplevel", check=False).rstrip("\n")
    if not root:
        sys.exit("not a git repo")
    me = my_email(root)
    # A shallow clone hides older commits and blames their lines on the boundary commit: never complete.
    complete = git(root, "rev-parse", "--is-shallow-repository", check=False).strip() == "false"
    files = [file_facts(root, path, me) for path in argv[2:]]
    print(json.dumps({"complete": complete, "files": files}, separators=(",", ":")))


if __name__ == "__main__":
    main(sys.argv)
