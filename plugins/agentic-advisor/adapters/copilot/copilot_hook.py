"""GitHub Copilot adapter (Copilot CLI and VS Code's Copilot agent): runs this plugin's Claude Code hooks, unchanged,
on Copilot's hook events. ../../.plugin/plugin.json points Copilot here; Claude Code reads .claude-plugin instead.

It reads the session from Copilot's own events.jsonl (copilot_transcript.py) and answers in Copilot's shape. As on
Kiro, the hook asks LinearB for the grade, so the model never needs the key. Always exits 0: Copilot refuses the tool
call when a PreToolUse hook fails.
"""

import fcntl
import json
import os
import re
import subprocess
import sys
import time

os.environ["AGENTIC_ADVISOR_SOURCE"] = "copilot"  # before hooklib reads it
SETTING = re.compile(r"^(LINEARB_[A-Z_]+)=(.*)$", re.M)
SAVED = ("/etc/linearb/agentic-advisor.env", os.path.expanduser("~/.config/linearb/agentic-advisor.env"))


def load_settings(paths=SAVED):
    """LINEARB_ settings saved by the company (/etc) or save-key.sh: Copilot's settings can't set variables. The
    shell's own win, then the company's."""
    shell, keyed = os.environ.get("LINEARB_API_TOKEN"), False
    for path in paths:
        try:
            with open(path, encoding="utf-8") as f:
                found = {name: value.strip() for name, value in SETTING.findall(f.read()) if value.strip()}
            key = found.get("LINEARB_API_TOKEN")
            if keyed or (shell and key and key != shell):  # never send a key to the address saved with another one
                found.pop("LINEARB_API_URL", None)
            keyed = keyed or bool(key and not shell)
            os.environ.update({name: value for name, value in found.items() if not os.environ.get(name)})
        except (OSError, ValueError):
            continue


load_settings()  # before the imports: they read the API's address
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "hooks"), os.path.join(HERE, "..", "common")]
import adapter  # noqa: E402
import copilot_transcript  # noqa: E402
import hooklib  # noqa: E402
from hooklib import HookEvent, as_dict, git  # noqa: E402
from transcript import is_doc  # noqa: E402

# Copilot's agents that don't change code: their spawn isn't held.
READ_ONLY_AGENTS = {"explore", "research", "code-review", "security-review", "rubber-duck"}
TYPED, TYPED_END = re.compile(r'The user explicitly invoked the "(/[^"\n]+)" skill\.'), "\n</skill-context>"
TYPED_ADVISOR = "The user ran the `agentic-advisor` skill: grade this repo with it now, from the figures below."


def typed_skill(prompt):
    """(skill, arguments) of a typed "/skill args", or None. The hook gets the skill's whole text, whose own words and
    sample ticket aren't the user's."""
    start, text = TYPED.match(prompt), prompt.rstrip()
    if not start or not text.endswith(TYPED_END):
        return None
    _, found, args = text[: -len(TYPED_END)].rpartition("\n\nARGUMENTS: ")
    return start[1], args if found else ""


class Session(adapter.Session):
    ID, FOLDER = r"[A-Za-z0-9_-]+", "copilot"

    def _source(self):
        home = os.environ.get("COPILOT_HOME") or os.path.expanduser("~/.copilot")
        path = os.path.join(home, "session-state", self.id, "events.jsonl")
        return path if self.id and os.path.isdir(os.path.dirname(path)) else ""  # the file can come after the first prompt


class Adapter(adapter.Adapter):
    TOOLS = copilot_transcript.TOOLS

    def run(self):
        self.session = Session(str(self.data.get("session_id") or ""), ".jsonl")
        if not self.session.source:  # a subagent's call: its id leads to no session, so it can't be held
            return
        for _ in range(6) if self.event == HookEvent.PROMPT else ():  # a new session's file comes ~0.1s after this starts
            if os.path.exists(self.session.source):
                break
            time.sleep(0.05)
        if self.event in (HookEvent.POST_TOOL, "PostToolUseFailure"):  # Copilot sends every tool's failure here
            return self.count_shell_edits("settle") if self.tool == "Bash" else None
        if self.tool == "Bash":
            return self.count_shell_edits("mark")
        typed = typed_skill(str(self.data.get("prompt") or ""))
        if typed:
            self.data["prompt"] = " ".join(typed).strip()
        self.typed_advisor = bool(typed) and "agentic-advisor" in typed[0]
        if self.event in (HookEvent.STOP, HookEvent.SESSION_END):
            lock = self.report_lock()  # noqa: F841 - held until this returns
            self.payload = self.claude_payload()
            return self.report()
        self.payload = self.claude_payload()
        if self.tool == "Skill":
            return self.on_skill()
        if self.tool in ("Edit", "Write"):
            return self.on_edit()
        self.trigger()

    def report_lock(self):
        """Quitting while Stop's report runs starts SessionEnd's, which deletes the copy: it waits for its turn."""
        path = self.session.file(".report") if self.session.copy else ""
        lock = open(path, "a") if path else None
        if lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
        return lock

    def on_edit(self):
        """Held until each repo it edits has its verdict: a patch can edit several files."""
        files, target = copilot_transcript.files_of(self.data.get("tool_input"), self.folder), self.payload["tool_input"]
        for path in self.one_per_repo([path for path in files if not is_doc(path)]):
            target["file_path"] = path
            if self.trigger():
                return  # a held edit never runs beside a shell command
        for path in files:
            target["file_path"] = path
            self.count_shell_edits("edit")

    @staticmethod
    def one_per_repo(files):
        found = {}
        for folder, path in {os.path.dirname(path): path for path in reversed(files)}.items():
            while not os.path.isdir(folder) and os.path.dirname(folder) != folder:  # a new file's folder may not exist yet
                folder = os.path.dirname(folder)
            found[git(folder, "rev-parse", "--show-toplevel")] = path
        return found.values()

    def edit_ends(self):
        return copilot_transcript.edit_ends(self.session.source)

    def claude_payload(self):
        """The payload Claude Code would send: its tool names and fields, and the converted session."""
        payload = dict(self.data)
        payload.pop("transcript_path", None)  # Copilot's own format
        if self.session.copy:
            try:
                self.effort = copilot_transcript.update(self.session.source, self.session.copy)["effort"]
                payload["transcript_path"] = self.session.copy
                payload["effort"] = {"level": self.effort}
            except Exception as e:  # the hooks still run, they let the work through without a transcript
                hooklib.log(f"copilot: error: {type(e).__name__}, could not read the session")
                hooklib.note("copilot_session", type(e).__name__)
        if self.tool:
            args = self.data.get("tool_input")
            payload["tool_name"], payload["tool_input"] = self.tool, copilot_transcript.tool_input(self.tool, args, self.folder)
            if self.tool == "Agent" and as_dict(args).get("agent_type") in READ_ONLY_AGENTS:
                payload["tool_input"]["subagent_type"] = "Explore"
        return payload

    def report(self):
        """Claude Code's three reporters, one after the other. Their sends go on after this exits, as on Claude Code."""
        self.env["AGENTIC_ADVISOR_GRADES"] = self.session.file(".grades")
        for name in ("report", "coding_activity"):
            self.hook(name)
        if self.event == HookEvent.SESSION_END:  # the copy holds prompts and code
            self.session.remove(".*")
        self.remove_old()
        self.hook("health")  # last: it reports this turn's failures too

    def trigger(self):
        """Whether the call is held."""
        answer = self.hook("trigger")
        if answer.get("permissionDecision") == "deny":
            self.answer(self.held(answer), "permissionDecisionReason", permissionDecision="deny")
            return True
        if self.event == HookEvent.PROMPT:
            nudge, prompt = answer.get("additionalContext") or "", str(self.data.get("prompt") or "")
            nudge = TYPED_ADVISOR if self.typed_advisor else nudge  # its text is already in the context
            return self.answer(self.on_prompt(nudge, prompt), "additionalContext")
        self.answer([answer.get("additionalContext") or ""], "additionalContext")

    def on_skill(self):
        """The skill grades from the hook's figures: a run no prompt asked for hasn't got them yet."""
        if "agentic-advisor" in self.payload["tool_input"]["skill"]:
            self.answer([self.signals(reuse=True)], "additionalContext")

    @staticmethod
    def answer(texts, field, **more):
        """Copilot reads these fields at the top level. A failure on the way still answers with the texts it got."""
        found = []
        try:
            for text in texts:
                found.append(text)
        finally:
            if any(found):
                print(json.dumps({**more, field: "\n".join(found)}))


def main():
    raw = sys.stdin.buffer.read()
    try:
        data = as_dict(json.loads(raw))
    except ValueError:
        return
    if data.get("hook_event_name") == HookEvent.SESSION_END and "--detached" not in sys.argv:
        # Copilot kills this hook ~1.5s into an interactive exit: a process of its own finishes the report and cleanup.
        command = [sys.executable, "-EsB", os.path.realpath(__file__), "--detached"]
        quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        subprocess.Popen(command, stdin=subprocess.PIPE, start_new_session=True, **quiet).communicate(raw)
        return
    Adapter(data).run()


if __name__ == "__main__":
    hooklib.run(main)
