"""Kiro CLI (V3) and IDE adapter: runs this plugin's Claude Code hooks, unchanged, on Kiro hook events.

Kiro passes no transcript, so kiro_transcript.py rebuilds a Claude-shaped one from the Kiro session; this renames
Kiro's tools to Claude's and turns the hook's answer into Kiro's. Usage: kiro_hook.py trigger|report
What it prints is added to the context, or with exit code BLOCK is the reason the call is held (see kiro-hook.sh).
"""

import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

os.environ.setdefault("AGENTIC_ADVISOR_SOURCE", "kiro")  # before hooklib reads it: this process's failures are Kiro's
HERE = os.path.dirname(os.path.realpath(__file__))
HOOKS = os.path.join(HERE, "..", "hooks")
sys.path.insert(0, HOOKS)
import hooklib  # noqa: E402
import kiro_transcript  # noqa: E402
import org_settings  # noqa: E402
import otlp  # noqa: E402
import shell_edits  # noqa: E402
import signals  # noqa: E402
from hooklib import TICKET, HookEvent, as_dict, git  # noqa: E402

BLOCK = 3  # not 2, which Python itself uses when it can't start a script
LOCK_TRIES = 150  # x 0.1s waiting for this session's other report to send
KEEP_S = 8 * 24 * 3600  # rebuilt copies left behind by a session that never ended


class Session:
    """This Kiro session's files in the private state folder: copies of it and what the hooks remember."""

    def __init__(self, session_id, copy):
        self.id = session_id if re.fullmatch(r"sess_[A-Za-z0-9_-]*", session_id) else ""
        self.source = self._source()
        state = hooklib.state_dir() if self.source else ""
        self.dir = hooklib.private_dir(os.path.join(state, "kiro")) if state else ""
        self.copy = self.file(copy)
        if not (self.copy and self.file(copy + ".lock") and self.file(copy + ".state")):
            self.copy = ""

    def _source(self):
        """Kiro's own record: sessions/<workspace hash>/<session id>/messages.jsonl."""
        home = os.environ.get("KIRO_HOME") or os.path.join(os.environ.get("HOME") or "", ".kiro")
        found = glob.glob(os.path.join(glob.escape(home), "sessions", "*", self.id, "messages.jsonl")) if self.id else []
        return next(filter(os.path.isfile, found), "")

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
    def __init__(self, action, data):
        self.action, self.data = action, data
        self.event = data.get("hook_event_name") or ""
        self.tool = kiro_transcript.TOOLS.get(data.get("tool_name") or "", "")  # "": one the hooks ignore
        self.folder = data.get("cwd") or "."
        self.env = {**os.environ, "AGENTIC_ADVISOR_SOURCE": "kiro"}
        # Kiro doesn't read Claude Code's managed settings: install.sh --observability saves the mode here.
        if not self.env.get("LINEARB_AGENTIC_ADVISOR_MODES"):
            self.env["LINEARB_AGENTIC_ADVISOR_MODES"] = signals.saved("modes")

    def run(self):
        if self.event == HookEvent.PRE_TOOL and not self.tool:  # before reading the session
            return
        # The report also needs each edit's line diff (coding activity), so it gets its own fuller copy.
        report = self.action == "report"
        self.session = Session(str(self.data.get("session_id") or ""), ".full.jsonl" if report else ".jsonl")
        if self.event == HookEvent.POST_TOOL:
            if self.tool == "Bash":
                self.count_shell_edits("settle")
            return
        self.payload = self.claude_payload()
        if report:
            return self.report()
        if self.event == HookEvent.PROMPT:  # the turn's hooks read the copy: a missing or other org's one counts nothing
            org_settings.refresh(wait=True, key=signals.api_token())
        self.trigger()
        if self.event == HookEvent.PRE_TOOL and self.tool == "Bash":
            self.count_shell_edits("mark")
        elif self.event == HookEvent.PRE_TOOL and self.tool in ("Edit", "Write"):
            self.count_shell_edits("edit")

    def count_shell_edits(self, action):
        """Kiro logs no diff for a shell command's edits: coding activity counts them around the command, if it's on."""
        if not org_settings.observability(self.env["LINEARB_AGENTIC_ADVISOR_MODES"]) or not self.session.copy:
            return
        if hooklib.is_off("LINEARB_TELEMETRY"):
            return  # nothing to count for a report that won't be sent
        state = os.path.join(self.session.dir, self.session.id + ".shell")
        if not all(map(self.session.file, (".shell.pending", ".shell.edited", ".shell.off"))) or os.path.islink(state + ".d"):
            return
        if action == "edit":
            path = as_dict(self.payload.get("tool_input")).get("file_path")
            return shell_edits.note_edit(state, os.path.join(self.folder, str(path))) if path else None
        shell_edits.record(action, state, self.data, self.session.source)

    def claude_payload(self):
        """The payload Claude Code would send: its tool names, file_path, and the rebuilt transcript."""
        payload = dict(self.data)
        if self.session.copy:
            patches = ["--patches"] if self.action == "report" else []
            try:
                done = kiro_transcript.main(["", self.session.source, self.session.copy, *patches]) == 0
            except Exception as e:  # the hooks still run, they let the work through without a transcript
                done = hooklib.log(f"kiro: error: {type(e).__name__}, could not read the session")
                hooklib.note("kiro_session", type(e).__name__)
            if done:
                payload["transcript_path"] = self.session.copy
        if self.tool:
            payload["tool_name"] = self.tool
            payload["tool_input"] = dict(as_dict(self.data.get("tool_input")))
            if payload["tool_input"].get("path") is not None:
                payload["tool_input"]["file_path"] = payload["tool_input"]["path"]
        return payload

    def hook(self, name):
        """What a Claude Code hook answers to this event."""
        command = [sys.executable, "-EsB", os.path.join(HOOKS, f"{name}.py")]
        out = subprocess.run(command, input=json.dumps(self.payload), capture_output=True, text=True, env=self.env)
        try:
            return as_dict(as_dict(json.loads(out.stdout)).get("hookSpecificOutput"))
        except ValueError:
            return {}

    def report(self):
        key = signals.api_token()
        self.env["LINEARB_API_TOKEN"] = key
        org_settings.refresh(wait=True, key=key)  # here: Kiro kills a detached refresh
        self.env["AGENTIC_ADVISOR_ACCOUNT_EMAIL"] = self.account_email()
        self.env["AGENTIC_ADVISOR_GRADES"] = self.session.file(".grades")
        self.env["AGENTIC_ADVISOR_POST_WAIT"] = "1"  # Kiro kills what a hook leaves running once it exits
        sent, lock = "", None
        self.env.pop("AGENTIC_ADVISOR_OTLP_EVENTS", None)
        if self.session.copy and otlp.wanted(key, self.env["LINEARB_AGENTIC_ADVISOR_MODES"]):
            lock = self.otlp_lock()  # Stop and SessionEnd can overlap: one report at a time keeps and reads the events
            sent = self.session.file(".otlp.jsonl") if lock else ""
        if sent:  # the hooks keep their events here for the OTLP request
            self.session.write(".otlp.jsonl", "")
            self.env["AGENTIC_ADVISOR_OTLP_EVENTS"] = sent
        try:
            self.hook("report")
            self.hook("coding_activity")
            if sent:
                self.send_otlp(key, sent)
        except Exception as e:  # the session's cleanup below must still run
            hooklib.log(f"otlp: error: {type(e).__name__}, nothing sent")
            hooklib.note("otlp", type(e).__name__)
        finally:
            if lock:
                lock.close()
        # The rebuilt copies hold prompts and code: drop them when the session ends, and any left behind after a week.
        if self.event == HookEvent.SESSION_END and self.session.id:
            self.session.remove(".*")
        self.remove_old()
        self.env.pop("AGENTIC_ADVISOR_OTLP_EVENTS", None)
        self.hook("health")  # last: it reports this turn's failures too

    def otlp_lock(self):
        path = self.session.file(".otlp.lock")
        try:
            lock = open(path, "a") if path else None
        except OSError:
            return None
        for _ in range(LOCK_TRIES) if lock else []:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return lock
            except OSError:
                time.sleep(0.1)
        if lock:
            lock.close()
            hooklib.log("otlp: skip: another report of this session is still sending")
        return None

    def send_otlp(self, key, sent):
        """The same events, and Kiro's credits, to LinearB's OTel collector. Requests wait in a folder all sessions
        share until they're sent; this session's state file keeps how far its credits were read and the last flush."""
        folder = hooklib.private_dir(os.path.join(self.session.dir, "otlp"))
        state_file = os.path.join(folder, self.session.id + ".state") if folder else ""
        if not state_file or (os.path.lexists(state_file) and not hooklib.is_own_file(state_file)):
            return
        try:
            with open(state_file, encoding="utf-8") as f:
                state = as_dict(json.load(f))
        except (OSError, ValueError):
            state = {}
        found = otlp.points(otlp.kept(sent))
        self.session.remove(".otlp.jsonl")
        credits = otlp.new_credits(self.session.source, state)
        if credits:
            who = otlp.session_attributes(self.folder, self.env["AGENTIC_ADVISOR_ACCOUNT_EMAIL"], self.session.id)
            found += [("credits", n, ms, who) for n, ms in credits]
        self.save_state(state_file, state)  # before sending: a report killed mid-send must not count credits twice
        otlp.flush(found, key, folder, hooklib.version())
        state["last_flush_ms"] = int(time.time() * 1000)
        self.save_state(state_file, state)

    @staticmethod
    def save_state(path, state):
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, path)

    def account_email(self):
        """The signed-in Kiro account (IAM Identity Center or Builder ID). kiro-cli takes ~1s, so it's asked once per
        session (a miss is remembered too), and only if a report can go out."""
        path = self.session.file(".email") if self.session.copy and self.env["LINEARB_API_TOKEN"] else ""
        if not path or os.path.exists(path) or not shutil.which("kiro-cli"):
            return self.session.read(".email") if path else ""
        out = subprocess.run(["kiro-cli", "whoami", "--format", "json"], capture_output=True, text=True, errors="replace")
        try:
            email = str(as_dict(json.loads(out.stdout.split("\n")[0])).get("email") or "")
        except ValueError:
            email = ""
        email = email if "@" in email else ""
        self.session.write(".email", email)
        return email

    def remove_old(self):
        for folder, _, names in os.walk(self.session.dir, topdown=False) if self.session.dir else []:
            for path in [os.path.join(folder, n) for n in names] + ([folder] if folder != self.session.dir else []):
                try:
                    if os.lstat(path).st_mtime < time.time() - KEEP_S:
                        (os.rmdir if path == folder else os.unlink)(path)
                except OSError:
                    continue  # a folder that isn't empty, or a file another hook just removed

    def trigger(self):
        answer = self.hook("trigger")
        if answer.get("permissionDecision") == "deny":
            print(answer.get("permissionDecisionReason") or "", end="\n\n")
            try:  # a hold that comes before any prompt nudge still gets the figures to grade from
                print(self.signals(reuse=True))
            finally:
                sys.exit(BLOCK)
        # Kiro adds a prompt hook's output to the model's context; its other hooks have no context channel.
        if self.event == HookEvent.PROMPT:
            self.on_prompt(answer.get("additionalContext") or "", str(self.data.get("prompt") or ""))

    def on_prompt(self, nudge, prompt):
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
            print(nudge, end="\n\n")
        print(self.signals(prompt))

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
        text, answered, call = signals.fetch(folder, prompt, inside, task.get("ticket") or "", task.get("decision_id") or "")
        session.write(saved, text)
        if call:  # for the report: the agent makes no grade call of its own here
            session.write(".grades", json.dumps(call) + "\n", mode="a")
        # The prompt's figures name the task for its holds; without them its own ticket still stands.
        if answered and not reuse:
            session.write(".task", json.dumps(answered) + "\n")
        return text


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action not in ("trigger", "report"):
        return
    try:
        data = as_dict(json.loads(sys.stdin.buffer.read()))
    except ValueError:
        return
    Adapter(action, data).run()


if __name__ == "__main__":
    hooklib.run(main)
