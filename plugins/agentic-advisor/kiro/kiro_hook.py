"""Kiro CLI (V3) and IDE adapter: runs this plugin's Claude Code hooks, unchanged, on Kiro hook events.

Kiro passes no transcript, so kiro_transcript.py rebuilds a Claude-shaped one from the Kiro session; this renames
Kiro's tools to Claude's and turns the hook's answer into Kiro's. Usage: kiro_hook.py trigger|report
What it prints is added to the context, or with exit code BLOCK is the reason the call is held (see kiro-hook.sh).
"""

import fcntl
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

os.environ["AGENTIC_ADVISOR_SOURCE"] = "kiro"  # before hooklib reads it
PLUGIN = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..")
sys.path[:0] = [os.path.join(PLUGIN, "hooks"), os.path.join(PLUGIN, "shared")]
import adapter  # noqa: E402
import hooklib  # noqa: E402
import kiro_transcript  # noqa: E402
import org_settings  # noqa: E402
import otlp  # noqa: E402
import signals  # noqa: E402
from hooklib import HookEvent, as_dict  # noqa: E402

BLOCK = 3  # not 2, which Python itself uses when it can't start a script
LOCK_TRIES = 150  # x 0.1s waiting for this session's other report to send


class Session(adapter.Session):
    ID, FOLDER = r"sess_[A-Za-z0-9_-]*", "kiro"

    def _source(self):
        """Kiro's own record: sessions/<workspace hash>/<session id>/messages.jsonl."""
        home = os.environ.get("KIRO_HOME") or os.path.join(os.environ.get("HOME") or "", ".kiro")
        found = glob.glob(os.path.join(glob.escape(home), "sessions", "*", self.id, "messages.jsonl")) if self.id else []
        return next(filter(os.path.isfile, found), "")


class Adapter(adapter.Adapter):
    TOOLS = kiro_transcript.TOOLS

    def __init__(self, action, data):
        super().__init__(data)
        self.action = action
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

    def edit_ends(self):
        return kiro_transcript.edit_ends(self.session.source)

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

    def trigger(self):
        answer = self.hook("trigger")
        if answer.get("permissionDecision") == "deny":
            try:
                for text in self.held(answer):
                    print(text)
            finally:
                sys.exit(BLOCK)
        # Kiro adds a prompt hook's output to the model's context; its other hooks have no context channel.
        if self.event == HookEvent.PROMPT:
            for text in self.on_prompt(answer.get("additionalContext") or "", str(self.data.get("prompt") or "")):
                print(text)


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
