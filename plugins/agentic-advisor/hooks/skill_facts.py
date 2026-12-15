"""What the transcript says about the skill: when each verdict was printed, each run of the skill started and each
LinearB grade arrived, and in which turn. Missing values are "", so the hook can leave the tag out."""

import json
import os
import re

from hooklib import SKILL_FILE
from shell_command import ShellCommand
from transcript import (
    GRADE_PATH,
    GRADED,
    TYPED,
    blocks,
    epoch_ms,
    is_prompt,
    is_skill_call,
    message,
    never_ran,
    printed_lines,
)
from transcript import text_of, tool_input

SKIPPED = re.compile(r"LinearB: (.+?)(?: —)? skipped \(")
GRADE = re.compile(r'"decision_id"\s*:\s*"(d_[A-Za-z0-9]+)"(?:\s*,\s*"repo"\s*:\s*"([^"]*)")?')
# curl where a command starts, with the URL in that same command: a search or commit message that quotes it isn't a call.
GRADE_CALL = re.compile(
    r"(?:^|[;&|(\n])\s*(?:(?:if|then|else|do|!|\w+=\S*)\s+)*curl\s(?:\\\n|[^;&|\n])*" + GRADE_PATH + r"\b"
)
CURL_ERROR = re.compile(r"curl: \((\d+)\)(?:.*?returned error: (\d{3}))?")
MAX_EVIDENCE = 500


def _answers(text):
    """The grade calls' JSON answers in a command's output, however the agent reshaped them, each once."""
    decoder, found = json.JSONDecoder(), []
    for m in re.finditer(r"\{", text):
        try:
            answer, _ = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(answer, dict) and str(answer.get("decision_id") or "").startswith("d_") and answer not in found:
            found.append(answer)
    return found


def _grade_ids(text):
    """(decision id, repo) of each grade in a command's output. The pattern covers output that isn't whole JSON."""
    if '"decision_id"' not in text:
        return []
    return [(str(a["decision_id"]), str(a.get("repo") or "")) for a in _answers(text)] or GRADE.findall(text)


def _contexts(text, failed):
    """What LinearB told the agent in one command: an entry per answer and per failed call (one command can hold two)."""
    if never_ran(text):
        return []
    errors = [
        {"status": "unavailable", "error": f"http_{m[2]}" if m[2] else "no_response"} for m in CURL_ERROR.finditer(text)
    ]
    found = [received(a) for a in _answers(text)] + errors
    # It failed without curl saying why, for example because the answer wasn't JSON.
    return found or ([{"status": "unavailable", "error": "no_response"}] if failed else [])


def received(answer):
    """A grade call's answer as a context."""
    return {
        "status": "received",
        "decision_id": str(answer.get("decision_id") or ""),
        "repo": str(answer.get("repo") or ""),
        "grade": str(answer.get("grade") or ""),
        "evidence": str(answer.get("evidence") or "")[:MAX_EVIDENCE],
    }


class SkillFacts:
    """verdicts: {line: {turn, ts, decision_id}} by each line's first print; last_verdict: the last line printed.
    runs: [{id, turn, ts, started_by, outcome, repo, decision_id}]
    contexts: [{id, turn, ts, status, repo, decision_id, grade, evidence}]
    hook_grades: grade calls a hook made for the agent, oldest first, in the shape of a context."""

    def __init__(self, records, hook_grades=()):
        self.verdicts, self.last_verdict, self.runs, self.contexts = {}, "", [], []
        self._turn = 0
        self._grades = []  # (decision id, repo) of each grade since the task or run started
        self._run = None  # the skill run whose outcome isn't known yet
        self._asked = {}  # grade calls waiting for their answer: tool_use id -> turn
        self._hook_grades = []  # (decision id, repo); kept across tasks, as the agent reuses them
        waiting = list(hook_grades)
        for r in records:
            if not isinstance(r, dict) or r.get("isSidechain"):
                continue
            content, ts = message(r).get("content"), epoch_ms(r.get("timestamp"))
            if r.get("type") == "assistant":  # the reply's turn: a prompt's grade may be logged before the prompt
                while waiting and waiting[0]["ts"] <= ts:
                    self._on_hook_grade(waiting.pop(0))
            if r.get("type") == "user":
                self._on_user(r, content, ts)
            elif r.get("type") == "assistant":
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict):
                        self._on_block(block, ts)
        for grade in waiting:
            self._on_hook_grade(grade)

    def _on_hook_grade(self, grade):
        self.contexts.append({**grade, "turn": self._turn})
        if grade["decision_id"]:
            self._hook_grades.append((grade["decision_id"], grade["repo"]))

    def open_run(self):
        """The current run, when it may still be graded: a skipped one can be too."""
        return self._run if self._run and self._run["outcome"] != "graded" else None

    def _start(self, id_, started_by, ts):
        self._grades.clear()  # each run grades afresh
        self._run = {"id": id_, "turn": self._turn, "ts": ts, "started_by": started_by}
        self._run.update(outcome="no_verdict", repo="", decision_id="")
        self.runs.append(self._run)

    def _on_user(self, r, content, ts):
        results, prompt = blocks(content, "tool_result"), is_prompt(r, content)
        command = not prompt and not r.get("isMeta") and not results and "<command-name>" in text_of(content)
        self._turn += prompt
        if prompt or command:  # a new task has its own grade, and so does a slash command
            self._grades.clear()
            self._run = None
        if command and TYPED.search(text_of(content)):
            self._start(r.get("uuid") or f"typed-{len(self.runs)}", "user", ts)
        for x in results:
            text = text_of(x.get("content"))
            self._grades += _grade_ids(text)
            if x.get("tool_use_id") in self._asked:
                turn = self._asked.pop(x["tool_use_id"])
                for i, found in enumerate(_contexts(text, bool(x.get("is_error")))):
                    self.contexts.append({"id": f"{x['tool_use_id']}-{i}", "turn": turn, "ts": ts, **found})

    def _on_block(self, block, ts):
        name, n = block.get("name"), len(self.runs)
        if is_skill_call(block):
            self._start(block.get("id") or f"skill-{n}", "model", ts)
        elif name == "Read" and os.path.realpath(tool_input(block, "file_path")) == SKILL_FILE:
            if not self._run:  # without the Skill tool, the agent reads the file
                self._start(block.get("id") or f"read-{n}", "model", ts)
        elif name == "Bash" and GRADE_CALL.search(ShellCommand(tool_input(block, "command")).code):
            self._asked[block.get("id")] = self._turn
        for line in printed_lines(block):
            self._on_line(line, ts)

    def _on_line(self, line, ts):
        graded, skipped = GRADED.search(line), SKIPPED.search(line)
        if not graded and not skipped:
            return
        repo = (graded or skipped).group(1).strip(" —")
        decision_id = self._decision_id(repo) if graded else ""
        if graded:
            self.last_verdict = line
            self.verdicts.setdefault(line, {"turn": self._turn, "ts": ts, "decision_id": decision_id})
        if self._run and self._run["outcome"] != "graded":
            self._run.update(outcome="graded" if graded else "skipped", repo=repo, decision_id=decision_id)

    def _decision_id(self, repo):
        """The newest grade of the verdict's repo. A grade without a repo name counts only when it's the only one."""
        if len(self._grades) == 1 and not self._grades[0][1]:
            return self._grades[0][0]
        return next((i for i, r in reversed(self._hook_grades + self._grades) if r.lower() == repo.lower()), "")
