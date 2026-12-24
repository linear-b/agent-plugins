"""Grades the repo for Kiro's and Copilot's hooks, so the model gets the figures as context and never handles the token (Kiro's
approve-for-me check refuses a skill that calls an API with one).

Usage: signals.py <cwd> [prompt] [file] [ticket] [decision_id]   prints one "LinearB signals …" block
file: a held edit's path inside the repo; its local git counts (no names or emails) are graded in the same call.
ticket, decision_id: the task's, from its prompt's block, so a held edit's call keeps them.
"""

import json
import os
import re
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "hooks"))
from events import API_URL  # noqa: E402
from hooklib import TICKET, git, note, remote_url, token  # noqa: E402
from skill_facts import CURL_ERROR, received  # noqa: E402

GIT_FACTS = os.path.join(HERE, "..", "..", "skills", "agentic-advisor", "git_facts.py")
SSH_PORT = re.compile(r"^(ssh://git@(?:\[[^]]*\]|[^:/]*)):\d*/")
MAX_EVIDENCE = 1500
TIMEOUT_S = 6  # with the prompt's settings fetch (2.5s) and git_facts.py (~0.5s), stays inside Kiro's 10s


def api_token():
    """The shell's token, else the one saved by Kiro's install.sh --token."""
    return token() or saved("token")


def saved(name):
    """What Kiro's install.sh saved."""
    try:
        with open(os.path.join(HERE, "..", "kiro", name)) as f:
            return f.read().strip()
    except OSError:
        return ""


def ticket_key(cwd, prompt, ticket):
    """From the prompt, else the task, else the branch. Only a strict key is sent."""
    found = TICKET.search(prompt)
    key = found.group(0) if found else ticket
    if not key:
        found = re.search(r"[A-Za-z][A-Za-z0-9]+-[0-9]+", git(cwd, "branch", "--show-current"))
        key = found.group(0) if found else ""
    return key.upper() if TICKET.fullmatch(key.upper()) else ""


def fetch(cwd, prompt="", file="", ticket="", decision_id="", effort=""):
    """(the block for the model, the task {ticket, decision_id} or None, the call as an advisor context or None)"""

    def block(text, task=None, call=None):
        head = f"LinearB signals (fetched by the plugin hook for {API_URL}; use these, never call the API or read a token yourself):"
        level = f"\ncurrent_effort: {effort}" if effort else ""
        return f"{head}\n{text}{level}", task, call

    key = api_token()
    if not key:
        return block("unavailable: LINEARB_API_TOKEN not set")
    url = remote_url(SSH_PORT.sub(r"\1/", git(cwd, "config", "--get", "remote.origin.url")))
    if not url:
        return block(f"unavailable: no git remote in {cwd}")
    body = {"repo_url": url}
    if re.fullmatch(r"d_[A-Za-z0-9]+", decision_id):
        body["decision_id"] = decision_id
    if effort:
        body["current_effort"] = effort
    ticket = ticket_key(cwd, prompt, ticket)
    if ticket:
        body["ticket_key"] = ticket
    if file:  # unreadable history is missing data: never a repo-only grade passed off as the file's
        facts = subprocess.run([sys.executable, "-EsB", GIT_FACTS, cwd, file], capture_output=True, text=True)
        if facts.returncode or not facts.stdout:
            return block(f"unavailable: the git history of {file} could not be read (not a calm file)")
        counts = json.loads(facts.stdout)
        body.update(files=[f["path"] for f in counts["files"]], git=counts)

    answer, error = _grade(body, key)
    call = {"id": str(uuid.uuid4()), "ts": int(time.time() * 1000)}
    if answer is None:
        note("grade", error)
        call.update(status="unavailable", repo="", decision_id="", error=error)
        if error in ("http_401", "http_403"):
            why = "the token was refused (HTTP 401/403) — tell the user to refresh it"
        else:
            why = "the grade call failed (not a calm repo)"
        return block(f"unavailable: {why}", call=call)
    call.update(received(answer))
    task = {"ticket": ticket or None, "decision_id": answer.get("decision_id")}
    shown = {k: answer.get(k) for k in ("repo", "grade")}
    shown.update(evidence=str(answer.get("evidence") or "")[:MAX_EVIDENCE], decision_id=answer.get("decision_id"))
    if ticket:
        shown["ticket"] = ticket
    return block(_json(shown), task, call)


def _grade(body, key):
    """(LinearB's answer or None, why there is none). One call: LinearB grades the repo, incidents, ticket and file."""
    command = ["curl", "-fsS", "-H", "@-", "-H", "Content-Type: application/json", "-m", str(TIMEOUT_S)]
    command += ["-X", "POST", f"{API_URL}/api/v1/agentic-advisor/grade", "-d", _json(body)]
    out = subprocess.run(command, input=f"x-api-key: {key}\n", capture_output=True, text=True, errors="replace")
    try:
        answer = json.loads(out.stdout)
    except ValueError:
        answer = None
    if isinstance(answer, dict):
        return answer, ""
    failed = CURL_ERROR.search(out.stderr)
    return None, f"http_{failed[2]}" if failed and failed[2] else "no_response"


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    print(fetch(*(sys.argv[1:6] or ["."]))[0])
