"""The agent logs no diff for files a shell command edits: compare the repo's files before and after it.

record("mark"|"settle", <state>, <the hook's payload>, <ends>), from adapter.py. ends() -> ([(path, time)] of each edit
that ended, the last turn's end), from the agent's own log.
mark snapshots the repo before a shell command; settle, right after it, writes its line counts to
<state>.<time>.<command hash>.json, which session_log.py reads. The snapshot is a git tree built in
<state>.d (a private index and object folder, deleted by settle), so no file in the repo's own .git changes.
"""
import fcntl
import json
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager

from session_log import command_hash
from transcript import epoch_ms

BUDGET_S = 2  # for all of one run's git calls; a repo that needs more is skipped for the session
LEADING_CD = re.compile(r"""^\s*cd\s+((?:"[^"]*"|'[^']*'|[^\s"'])+)\s*(?:&&|;|\n)""")
# No hooks, file watcher, LFS or split index (git keeps its shared part in .git): run and write nothing of the repo's
GIT = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.splitIndex=false",
       "-c", "filter.lfs.clean=", "-c", "filter.lfs.process=", "-c", "filter.lfs.required=false"]  # fmt: skip


class Repo:
    def __init__(self, cwd, work):
        self.deadline = time.monotonic() + BUDGET_S
        self.root, self.env, self.work = cwd, None, work
        self.root = self.git("rev-parse", "--show-toplevel").strip("\n")
        paths = self.git("rev-parse", "--git-path", "index", "--git-path", "objects").splitlines()
        self.index, objects = (os.path.join(self.root, p) for p in paths)
        self.env = {
            **os.environ,
            "GIT_OPTIONAL_LOCKS": "0",  # or the status `add` runs in a submodule rewrites its index
            "GIT_INDEX_FILE": os.path.join(work, "index"),
            "GIT_OBJECT_DIRECTORY": os.path.join(work, "objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects,
        }

    def git(self, *args, check=True, stdin=None):
        left = max(0.01, self.deadline - time.monotonic())
        out = subprocess.run([*GIT, "-C", self.root, *args], input=stdin, capture_output=True, env=self.env,
                             timeout=left, check=check)  # fmt: skip
        return os.fsdecode(out.stdout)

    def tree(self):
        """The id of a tree holding every file as it is now, ignored ones left out."""
        if os.path.exists(self.index):  # its file stats (and own mtime) spare git from reading unchanged files
            shutil.copy2(self.index, self.env["GIT_INDEX_FILE"])
        self.git("add", "-A", "--ignore-errors", check=False)
        return self.git("write-tree", "--missing-ok").strip()

    def changes(self, before, after):
        """(status, path, added, deleted) of each text file that differs; a moved file counts only its edited lines."""
        fields = iter(self.git("diff", "--raw", "--numstat", "-z", "-M", "-l100", "--no-ext-diff", "--no-textconv",
                               "--ignore-submodules=all", before, after).split("\0"))  # fmt: skip
        status, out = {}, []
        for field in fields:
            if field.startswith(":"):  # raw: ":<modes> <ids> <status>", path (a move: old path, new path)
                kind, path = field.rsplit(" ", 1)[1][0], next(fields)
                status[next(fields) if kind == "R" else path] = kind
            elif field:  # numstat: "<added>\t<deleted>\t<path>" (a move: no path, then old path, new path)
                added, deleted, path = field.split("\t", 2)
                if not path:
                    _, path = next(fields), next(fields)
                if added.isdigit() and deleted.isdigit():  # "-" for a binary file
                    out.append((status.get(path), path, int(added), int(deleted)))
        return out

    def lfs(self, paths):
        """The paths git LFS stores: snapshots hold a pointer for an unchanged one, so their counts are wrong."""
        out = self.git("check-attr", "-z", "--stdin", "filter", stdin=os.fsencode("\0".join(paths))).split("\0")
        return {path for path, value in zip(out[::3], out[2::3]) if value == "lfs"}


def _command(payload):
    """The command's hash and the folder it works in."""
    inp = payload.get("tool_input") or {}
    command = str(inp.get("command") or "")
    cwd = os.path.join(payload.get("cwd") or ".", inp.get("cwd") or "")
    cd = LEADING_CD.match(command)
    if cd:
        target = os.path.join(cwd, os.path.expanduser(cd.group(1).strip("'\"")))
        cwd = target if os.path.isdir(target) else cwd  # `cd "$DIR"`: only the shell knows where
    return command_hash(command), cwd


def _only_tracking(repo, change, since):
    """A file that git began or stopped ignoring or tracking (.gitignore edit, `git add -f`), not one that was written."""
    status, path = change[:2]
    path = os.path.join(repo.root, path)
    if status == "D":
        return os.path.isfile(path)
    return status == "A" and os.path.lexists(path) and os.lstat(path).st_ctime_ns < since


@contextmanager
def _edited(state, mode):
    """The file of noted edits, locked: the agent runs the hooks of parallel tools at the same time."""
    with open(state + ".edited", mode, encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield f


def note_edit(state, path):
    """The agent can edit a file while a shell command runs: its lines are the edit's, not the command's."""
    with _edited(state, "a") as f:
        f.write(json.dumps([os.path.realpath(path), time.time_ns()]) + "\n")


def _notes(f):
    """The noted edits -> {file: [time of each]}."""
    out = {}
    try:
        for path, at in map(json.loads, f):
            out.setdefault(path, []).append(at)
    except ValueError:
        pass
    return out


def _running(notes, ends, folder):
    """The noted edits still to land, by the agent's log; a file's only edit has also landed once the file is written."""
    ended, turn_end = ends() if notes else ([], "")
    out = {}
    for path, times in notes.items():
        times = [at for at in times if not turn_end or at // 10**6 > epoch_ms(turn_end)]  # a cancelled turn logs no end
        if not times or (len(times) == 1 and os.path.exists(path) and os.stat(path).st_mtime_ns >= times[0]):
            continue
        done = [at for p, at in ended if os.path.realpath(os.path.join(folder, p)) == path]
        if sum(epoch_ms(at) >= times[0] // 10**6 for at in done) < len(times):
            out[path] = times
    return out


def forget_landed(state, ends, folder):
    """Keeps only the notes of edits still running. Emptied, never deleted: another hook may be waiting on its lock."""
    try:
        with _edited(state, "r+") as f:
            running = _running(_notes(f), ends, folder)
            f.seek(0)
            f.truncate()
            f.writelines(json.dumps([path, at]) + "\n" for path, times in running.items() for at in times)
    except FileNotFoundError:  # no edit yet
        pass


def mark(state, payload):
    work, at = state + ".d", time.time_ns()
    os.makedirs(os.path.join(work, "objects"), mode=0o700)
    key, cwd = _command(payload)
    repo = Repo(cwd, work)
    with open(state + ".pending", "w") as f:
        json.dump({"key": key, "cwd": cwd, "at": at, "tree": repo.tree()}, f)


def settle(state, payload):
    with open(state + ".pending") as f:
        before = json.load(f)
    if before["key"] != _command(payload)[0]:
        return False  # another command's: keep the snapshot for its own settle
    repo = Repo(before["cwd"], state + ".d")
    edited = {}
    if os.path.exists(state + ".edited"):
        with _edited(state, "r") as f:
            edited = _notes(f)
    changes = [c for c in repo.changes(before["tree"], repo.tree()) if not _only_tracking(repo, c, before["at"])
               and os.path.realpath(os.path.join(repo.root, c[1])) not in edited]  # fmt: skip
    lfs = repo.lfs([path for _, path, _, _ in changes]) if changes else ()
    # A name that isn't UTF-8 would fail the whole report: its bad bytes become "?"
    files = [{"filePath": os.path.join(repo.root, path).encode("utf-8", "replace").decode(), "added": added, "deleted": deleted}
             for _, path, added, deleted in changes if path not in lfs]  # fmt: skip
    if files:
        out = f"{state}.{time.time_ns()}.{before['key']}.json"
        with open(out + ".tmp", "w") as f:
            json.dump(files, f)
        os.replace(out + ".tmp", out)


def clear(state, ends, folder):
    shutil.rmtree(state + ".d", ignore_errors=True)
    try:
        os.unlink(state + ".pending")
    except OSError:
        pass
    forget_landed(state, ends, folder)


def record(action, state, payload, ends):
    """Snapshots the repo, or counts what changed since. A failure only loses this command's counts."""
    folder = payload.get("cwd") or "."
    if action == "mark":  # one left by a command that never ran or was interrupted
        clear(state, ends, folder)
    try:
        if not os.path.exists(state + ".off"):
            kept = (mark if action == "mark" else settle)(state, payload)
            ok = action == "mark" or kept is False
        else:
            ok = False
    except subprocess.TimeoutExpired:
        ok = False
        open(state + ".off", "w").close()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        ok = False
    if not ok:
        clear(state, ends, folder)
