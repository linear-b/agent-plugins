"""The base of an agent's adapter (../kiro/, ../copilot/): runs this plugin's Claude Code hooks, unchanged, on that agent's events.

An adapter converts its agent's session to a Claude-shaped transcript, renames its tools to Claude's, and answers in its
agent's shape. It sets AGENTIC_ADVISOR_SOURCE before importing this.
"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
HOOKS = os.path.join(HERE, "..", "..", "hooks")
sys.path[:0] = [HERE, HOOKS]
import hooklib  # noqa: E402
import org_settings  # noqa: E402
import shell_edits  # noqa: E402
import signals  # noqa: E402
from hooklib import TICKET, as_dict, git  # noqa: E402

KEEP_S = 8 * 24 * 3600  # converted copies left behind by a session that never ended


class Session:
    """This session's files in the private state folder: copies of it and what the hooks remember."""

    ID, FOLDER = "", ""  # the pattern of the agent's session ids, and its folder in there

    def __init__(self, session_id, copy):
        self.id = session_id if re.fullmatch(self.ID, session_id) else ""
        self.source = self._source()
        state = hooklib.state_dir() if self.source else ""
        self.dir = hooklib.private_dir(os.path.join(state, self.FOLDER)) if state else ""
        self.copy = self.file(copy)
        if not (self.copy and self.file(copy + ".lock") and self.file(copy + ".state")):
            self.copy = ""

    def _source(self):
        """The agent's own record of this session, or ""."""
        raise NotImplementedError

    def file(self, suffix):
        """The path, or "" when it can't be used: never read or write through a planted link or file."""
        path = os.path.join(self.dir, self.id + suffix)
        return path if self.dir and (not os.path.lexists(path) or hooklib.is_own_file(path)) else ""

    def read(self, suffix):
        path = self.file(suffix)
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def write(self, suffix, text, mode="w"):
        path = self.file(suffix) if self.copy else ""
        if path:
            with open(path, mode, encoding="utf-8") as f:
                f.write(text)

    def remove(self, pattern):
        for path in glob.glob(os.path.join(glob.escape(self.dir), self.id + pattern)) if self.dir else []:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, ignore_errors=True)
            else:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass  # an overlapping report of this session removed it first


class Adapter:
    TOOLS = {}  # the agent's tool names -> Claude's

    def __init__(self, data):
        self.data = data
        self.event = data.get("hook_event_name") or ""
        self.tool = self.TOOLS.get(data.get("tool_name") or "", "")  # "": one the hooks ignore
        self.folder = data.get("cwd") or "."
        self.effort = ""  # the model's current level, when the agent tells it
        self.env = {**os.environ, "AGENTIC_ADVISOR_SOURCE": hooklib.SOURCE}

    def edit_ends(self):
        """([(path, time)] of each edit that ended, the last turn's end), from the agent's log."""
        raise NotImplementedError

    def count_shell_edits(self, action):
        """The agent logs no diff for a shell command's edits: coding activity counts them around the command, if it's on."""
        if not org_settings.observability(self.env.get("LINEARB_AGENTIC_ADVISOR_MODES")) or not self.session.copy:
            return
        if hooklib.is_off("LINEARB_TELEMETRY"):
            return  # nothing to count for a report that won't be sent
        state = os.path.join(self.session.dir, self.session.id + ".shell")
        if not all(map(self.session.file, (".shell.pending", ".shell.edited", ".shell.off"))) or os.path.islink(state + ".d"):
            return
        if action == "edit":
            path = as_dict(self.payload.get("tool_input")).get("file_path")
            return shell_edits.note_edit(state, os.path.join(self.folder, str(path))) if path else None
        shell_edits.record(action, state, self.data, self.edit_ends)

    def hook(self, name):
        """What a Claude Code hook answers to this event."""
        command = [sys.executable, "-EsB", os.path.join(HOOKS, f"{name}.py")]
        out = subprocess.run(command, input=json.dumps(self.payload), capture_output=True, text=True, env=self.env)
        try:
            return as_dict(as_dict(json.loads(out.stdout)).get("hookSpecificOutput"))
        except ValueError:
            return {}

    def remove_old(self):
        for folder, _, names in os.walk(self.session.dir, topdown=False) if self.session.dir else []:
            for path in [os.path.join(folder, n) for n in names] + ([folder] if folder != self.session.dir else []):
                try:
                    if os.lstat(path).st_mtime < time.time() - KEEP_S:
                        (os.rmdir if path == folder else os.unlink)(path)
                except OSError:
                    continue  # a folder that isn't empty, or a file another hook just removed

    def held(self, answer):
        """The texts of a hold. One that comes before any prompt nudge still gets the figures to grade from."""
        yield f"{answer.get('permissionDecisionReason') or ''}\n"
        yield self.signals(reuse=True)

    def on_prompt(self, nudge, prompt):
        """The texts to add to the model's context."""
        session, ticket = self.session, TICKET.search(prompt)
        if session.copy:  # every prompt is a new task: no grade, ticket or decision_id carries over from the last one
            session.remove(".task")
            session.remove(".signals.*")
            if ticket:
                session.write(".task", json.dumps({"ticket": ticket.group(0)}) + "\n")
        # The nudge comes once per session; a later prompt naming a ticket still gets that ticket's figures, but only
        # if this session got figures before: off and baseline sessions never are.
        nudged = session.copy and os.path.isfile(session.file(".nudged"))
        if not nudge and not (ticket and nudged and org_settings.effort_optimization()):  # the org may turn it off mid-session
            return
        if nudge:
            yield f"{nudge}\n"
        yield self.signals(prompt)

    def signals(self, prompt="", reuse=False):
        """The LinearB figures of this repo: the hook holds the token, never the model. A prompt fetches them (its
        ticket may differ) and they're saved for the session's holds; a held edit also sends its file's git counts."""
        session, folder, inside = self.session, self.folder, ""
        path = str(as_dict(self.payload.get("tool_input")).get("file_path") or "")
        at = folder
        if path:  # a held edit is graded for the edited file's repo, which may not be the session's
            path = os.path.join(folder, path)
            at = os.path.dirname(path)
            while not os.path.isdir(at) and os.path.dirname(at) != at:  # a new file's folder may not exist yet
                at = os.path.dirname(at)
        root = git(at, "rev-parse", "--show-toplevel")
        folder = root or folder
        saved = ".signals." + hooklib.sha1(folder)[:12]
        if path and root:  # git gives the path inside the repo, so a symlinked folder (macOS /var) still matches
            inside = git(at, "rev-parse", "--show-prefix") + os.path.relpath(path, at)
            saved += "." + hooklib.sha1(inside)[:12]
        known = session.read(saved) if reuse and session.copy else ""
        if known:
            return known
        session.write(".nudged", "")
        try:  # a hold's call keeps the current task's ticket and decision_id, in any repo
            task = as_dict(json.loads(session.read(".task") if session.copy else ""))
        except ValueError:
            task = {}
        text, answered, call = signals.fetch(
            folder, prompt, inside, task.get("ticket") or "", task.get("decision_id") or "", self.effort
        )
        session.write(saved, text)
        if call:  # for the report: the agent makes no grade call of its own here
            session.write(".grades", json.dumps(call) + "\n", mode="a")
        # The prompt's figures name the task for its holds; without them its own ticket still stands.
        if answered and not reuse:
            session.write(".task", json.dumps(answered) + "\n")
        return text
