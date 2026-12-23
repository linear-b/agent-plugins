"""What converting any agent's session log to a Claude Code transcript needs."""

import glob
import hashlib
import json
import re

from shell_command import ShellCommand

MAX_CARRIED = 500  # tool calls remembered across runs; one still open after that many is dropped
LOCK_TRIES = 30  # x 0.1s waiting for a parallel hook converting the same session
PR_URL = re.compile(r"^https?://\S+/pull/\d+\s*$", re.M)  # alone on its line, as `gh pr create` prints it
PR_EXISTS = re.compile(r"a pull request for branch .* already exists")
# No PR, or another command that can print a PR's URL alone on its line.
NOT_OPENED = re.compile(r"\sgh\s+pr\s+(?:view|list)\b[^;&|\n]*\s(?:-q|--jq|-t|--template)\b|\s--dry-run\b")


def new_lines(path, offset):
    """Complete lines from offset on -> (lines, new offset). The agent may be mid-write on the last one."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    end = data.rfind(b"\n") + 1
    return data[:end].decode("utf-8", "replace").split("\n")[:-1], offset + end


def opened_pr(command, output):
    """`gh pr create` prints the new PR's URL; when there already is one, it says so and prints that one's.
    The IDE can log a failed command as a success, so the output decides. Unclear counts as no."""
    code = ShellCommand(command).code
    if not ShellCommand.PR_CREATE.search(code) or NOT_OPENED.search(" " + code):
        return False
    return bool(PR_URL.search(output)) and not PR_EXISTS.search(output)


def command_hash(command):
    return hashlib.sha256(command.encode("utf-8", "replace")).hexdigest()[:16]


def shell_diff(prefix, command, used):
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
