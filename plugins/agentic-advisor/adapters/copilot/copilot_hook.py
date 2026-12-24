"""GitHub Copilot adapter (Copilot CLI and VS Code's Copilot agent): runs this plugin's Claude Code hooks, unchanged,
on Copilot's hook events. ../../.plugin/plugin.json points Copilot here; Claude Code reads .claude-plugin instead.

It reads the session from Copilot's own events.jsonl (copilot_transcript.py) and answers in Copilot's shape. As on
Kiro, the hook asks LinearB for the grade, so the model never needs the key. Always exits 0: Copilot refuses the tool
call when a PreToolUse hook fails.
"""

import json
import os
import re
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
from hooklib import HookEvent, as_dict  # noqa: E402
from transcript import is_doc  # noqa: E402

# Copilot's agents that don't change code: their spawn isn't held.
READ_ONLY_AGENTS = {"explore", "research", "code-review", "security-review", "rubber-duck"}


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
        if self.event == HookEvent.POST_TOOL:
            return self.count_shell_edits("settle")
        if self.tool == "Bash":
            return self.count_shell_edits("mark")
        self.payload = self.claude_payload()
        if self.event in (HookEvent.STOP, HookEvent.SESSION_END):
            return self.report()
        if self.tool == "Skill":
            return self.on_skill()
        held = self.trigger()
        if self.tool in ("Edit", "Write") and not held:  # a held edit never runs beside a shell command
            self.count_shell_edits("edit")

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
            if isinstance(args, str):  # a patch can edit several files: held for the first that isn't a doc
                code = [path for path in copilot_transcript.PATCHED.findall(args) if not is_doc(path)]
                payload["tool_input"].update({"file_path": copilot_transcript.in_folder(self.folder, code[0])} if code else {})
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
    try:
        data = as_dict(json.loads(sys.stdin.buffer.read()))
    except ValueError:
        return
    Adapter(data).run()


if __name__ == "__main__":
    hooklib.run(main)
