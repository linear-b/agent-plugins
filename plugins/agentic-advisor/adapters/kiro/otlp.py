"""Kiro's counts as OTLP/JSON metrics to LinearB's collector, beside the custom-metric events. Stdlib and curl only.

Only with an lb_agentic_ key. Each report sends one request: the events the hooks built plus Kiro's new credits.
Counts and the names of tools, skills, MCP servers and grades only: never code, prompts, file paths or commands.
A request that fails is saved, without the key, in a folder all Kiro sessions share, and sent again unchanged by the
next report of the same UTC day. The collector files a request under the day it arrives and names it by its content,
so a resend never counts twice, and one from an earlier day would count on the wrong day: those are dropped.
"""

import calendar
import json
import os
import re
import subprocess
import time
import uuid

import hooklib
import org_settings
from hooklib import TICKET, as_dict, git, log, note

URL = (os.environ.get("LINEARB_OTLP_URL") or "https://otlp.linearb.io").rstrip("/") + "/v1/metrics"
KEY_PREFIX = "lb_agentic_"
SERVICE = "linearb-agentic-advisor-kiro"
PREFIX = "linearb_agentic_advisor."
BUDGET_S = 6  # every send of one report together; Kiro gives the report hook 30s
MAX_SENDS = 4  # requests per report: the oldest saved ones first, this report's last
MAX_SAVED = 50
MAX_SEEN = 500  # credit records remembered, so a file Kiro rewrote never counts one twice
TAIL = 64  # bytes before the read offset that must be unchanged, or the file was rewritten
DELTA = 1  # AGGREGATION_TEMPORALITY_DELTA: each point is what happened since the last report
# Custom-metric tags of a coding_activity event that become an OTel metric of the same name.
ACTIVITY = (
    "ai_lines_added",
    "ai_lines_deleted",
    "shell_lines_added",
    "shell_lines_deleted",
    "edits_proposed",
    "edits_applied",
    "edits_rejected",
    "edits_user_modified",
    "commits",
    "prs",
)


def wanted(key, modes):
    """Coding telemetry is on and the key is the Agentic Advisor's: a general API token keeps custom metrics only."""
    on = org_settings.observability(modes) and not hooklib.is_off("LINEARB_TELEMETRY")  # the org's choice first
    return on and key.startswith(KEY_PREFIX)


def kept(path):
    """The custom-metric payloads events.send kept for this report (AGENTIC_ADVISOR_OTLP_EVENTS)."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().split("\n")
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def attributes(email, repo, branch, ticket, session_id):
    return {"user.email": email, "repo": repo, "branch": branch, "ticket": ticket, "session.id": session_id}


def points(payloads):
    """Custom-metric payloads -> (metric, value, ms, attributes). Zeros are left out: a missing count sums the same."""
    found = []
    for p in payloads:
        if not isinstance(p, dict):
            continue
        tags, name, value = as_dict(p.get("tags")), p.get("metric_name"), p.get("value")
        common = attributes(
            str(as_dict(p.get("entity")).get("contributor_email") or ""),
            str(tags.get("repo") or ""),
            str(tags.get("branch") or ""),
            str(tags.get("ticket") or ""),
            str(tags.get("session_id") or ""),
        )
        ms = _int(p.get("timestamp"))

        def add(metric, n, **label):
            if n > 0:
                found.append((metric, n, ms, {**common, **label}))

        if name == "agentic_advisor.coding_activity":
            for tag in ACTIVITY:
                add(f"coding_activity.{tag}", _int(tags.get(tag)))
            listed = 0
            for part in str(tags.get("file_types") or "").split(","):
                ext, _, n = part.rpartition(":")
                add("coding_activity.files_touched", _int(n), **{"file.extension": ext})
                listed += max(_int(n), 0)
            rest = _int(tags.get("files_touched")) - listed  # file_types lists the top 10 extensions only
            add("coding_activity.files_touched", rest, **{"file.extension": "other"})
        elif name == "agentic_advisor.turn":
            add("turn.count", _int(tags.get("prompts")))
            add("turn.active_seconds", _int(value))
        elif name == "agentic_advisor.tool_usage":
            tool, skill, calls = str(tags.get("tool_name") or ""), str(tags.get("skill_name") or ""), _int(value)
            add("tool.calls", calls - _int(tags.get("typed")), **{"tool.name": tool})  # a typed skill isn't a call
            if skill:
                add("skill.uses", calls, **{"skill.name": skill})
            if tool.startswith("mcp_"):
                add("mcp.calls", calls, **{"mcp.server": tool[len("mcp_") :]})
        elif name == "agentic_advisor.effort_decision" and tags.get("phase") == "decision":
            add("grade.count", 1, grade=str(tags.get("effort_level") or ""))
    return found


def new_credits(source, state):
    """Kiro's usage_summary records added since the last report -> [(credits, ms)]. Updates state in place.
    Only those from the UTC day of the session's first report on: one that predates this sender sends no older ones."""
    offset, seen = _int(state.get("offset")), list(state.get("seen") or [])
    since = state.setdefault("since_ms", calendar.timegm(time.gmtime()[:3] + (0, 0, 0, 0, 0, 0)) * 1000)
    try:
        with open(source, "rb") as f:
            f.seek(max(0, offset - TAIL))
            if f.read(min(offset, TAIL)).hex() != state.get("tail", ""):
                offset = 0  # Kiro rewrote the file, even if it grew back: seen keeps what was already counted
            f.seek(offset)
            data = f.read()
            end = data.rfind(b"\n") + 1  # Kiro may be mid-write on the last line
            state["offset"] = offset + end
            f.seek(max(0, state["offset"] - TAIL))
            state["tail"] = f.read(min(state["offset"], TAIL)).hex()
    except OSError:
        return []
    found = []
    for line in data[:end].split(b"\n"):
        if b"usage_summary" not in line:
            continue
        try:
            record = as_dict(json.loads(line))
        except ValueError:
            continue
        payload, stamp = as_dict(record.get("payload")), str(record.get("timestamp") or "")
        rid = str(record.get("id") or stamp)
        if payload.get("type") != "usage_summary" or rid in seen or _ms(stamp) < since:
            continue
        seen.append(rid)
        credits = sum(
            float(s["usage"])
            for s in payload.get("promptTurnSummaries") or []
            if isinstance(s, dict) and s.get("unit") == "credit" and isinstance(s.get("usage"), (int, float))
        )
        if credits > 0:
            found.append((credits, _ms(stamp)))
    state["seen"] = seen[-MAX_SEEN:]
    return found


def _ms(stamp):
    try:
        return calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S")) * 1000
    except ValueError:
        return int(time.time() * 1000)


def session_attributes(folder, email, session_id):
    """For a count no hook event carries (credits): the session folder's repo and branch, and who works there."""
    url = hooklib.repo_url(folder)
    branch = git(folder, "rev-parse", "--abbrev-ref", "HEAD")
    branch = "" if branch == "HEAD" else branch
    ticket = TICKET.search(branch)
    email = email if "@" in email else git(folder, "config", "user.email")
    repo = os.path.basename(url)[: -len(".git")] if url else ""
    return attributes(email if "@" in email else "", repo, branch, ticket.group(0) if ticket else "", session_id)


def request(found, version):
    """The OTLP/JSON body: one sum metric per name, a delta point per count."""
    metrics = {}
    for metric, value, ms, attrs in found:
        nano = str(ms * 1_000_000)
        metrics.setdefault(PREFIX + metric, []).append(
            {
                "startTimeUnixNano": nano,
                "timeUnixNano": nano,
                "asDouble": float(value),
                "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attrs.items() if v],
            }
        )
    resource = [{"key": "service.name", "value": {"stringValue": SERVICE}}]
    if version:
        resource.append({"key": "service.version", "value": {"stringValue": version}})
    metrics = [
        {"name": n, "sum": {"dataPoints": d, "aggregationTemporality": DELTA, "isMonotonic": True}}
        for n, d in metrics.items()
    ]
    scope = {"scope": {"name": "agentic-advisor", "version": version}, "metrics": metrics}
    body = {"resourceMetrics": [{"resource": {"attributes": resource}, "scopeMetrics": [scope]}]}
    return json.dumps(body, separators=(",", ":"))


def flush(found, key, folder, version=""):
    """Save this report's request in the shared folder, then send what it holds for today, oldest first, within
    BUDGET_S. A sent or refused request is deleted; one that may succeed later stays for the next report."""
    today = time.strftime("%Y-%m-%d", time.gmtime())
    saved = _saved(folder, today)
    if found:
        path = os.path.join(folder, f"{today}.{time.time_ns()}.{uuid.uuid4().hex[:8]}.json")
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(request(found, version))
            saved.append(path)
        except OSError:
            log("otlp: error: could not save the request")
    for path in saved[:-MAX_SAVED]:
        _remove(path)
    deadline = time.monotonic() + BUDGET_S
    for path in saved[-MAX_SAVED:][:MAX_SENDS]:
        left = deadline - time.monotonic()
        if left < 1:
            break
        outcome, retry = _post(path, key, min(5, left))
        log(f"otlp: {os.path.basename(path)} -> {outcome}{', kept to resend' if retry else ''}")
        if not outcome.startswith("HTTP 2"):
            note("otlp", _reason(outcome))
        if retry:
            break  # the collector or the network is down: the others wait too
        _remove(path)


def _saved(folder, today):
    """Today's saved requests, oldest first. An earlier day's would land on the wrong day: they're removed."""
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
    except OSError:
        return []
    paths = []
    for name in names:
        path = os.path.join(folder, name)
        if not hooklib.is_own_file(path):
            continue
        if name.startswith(today + "."):
            paths.append(path)
        else:
            _remove(path)
    return paths


def _remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass  # another session's report sent it first


def _reason(outcome):
    """"HTTP 404" -> http_404, "curl exit 28 (...)" -> curl_28, "error: TimeoutExpired" -> TimeoutExpired."""
    words = outcome.split(" ")
    return f"http_{words[1]}" if words[0] == "HTTP" else f"curl_{words[2]}" if words[0] == "curl" else words[-1]


def _post(path, key, timeout):
    """(outcome for the log, whether to keep it). The key goes on stdin, never in argv or the saved file."""
    command = ["curl", "-sS", "-o", os.devnull, "-w", "%{http_code}", "-m", str(int(timeout)), "--connect-timeout", "3"]
    command += ["-X", "POST", URL, "-H", "@-", "-H", "Content-Type: application/json", "--data-binary", f"@{path}"]
    try:
        out = subprocess.run(
            command, input=f"x-auth-key: {key}\n", capture_output=True, text=True, errors="replace", timeout=timeout + 2
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"error: {type(e).__name__}", True
    code = out.stdout.strip()[-3:]
    if out.returncode or not code.isdigit() or code == "000":
        why = re.sub(r"\s+", " ", out.stderr.replace(key, "<key>"))[:200]
        return f"curl exit {out.returncode} ({why})", True
    return f"HTTP {code}", code in ("408", "429") or code.startswith("5")
