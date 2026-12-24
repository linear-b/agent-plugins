"""Coding observability (opt-in): on Stop and SessionEnd, reports what the agent did since the last report. One
agentic_advisor.coding_activity event per repo, one agentic_advisor.turn event per turn and one agentic_advisor.tool_usage
event per tool per turn. Counts and the names of tools, skills and MCP servers only, never code or prompts.

Off unless LINEARB_AGENTIC_ADVISOR_MODES lists "observability" (or "all").
"""

import fcntl
import json
import os
import shutil
import tempfile
import time
from collections import Counter

import events
import hooklib
import org_settings
from activity_repos import Repo, collect, make_find_commits, make_repo_root
from activity_turns import CALL_COUNTS, collect_turns
from events import Metric
from hooklib import SOURCE, Hook, HookEvent, counts_tokens, git, identity, log, repo_url
from transcript import epoch_ms, is_prompt, message, sum_tokens

MAX_CARRIED_CALLS = 200
MAX_CARRIED_COMMITS = 100
MAX_CARRIED_TURNS = 20  # turn starts and replies remembered between reports
LOCK_TRIES = 50  # x 0.1s waiting for another report of the same session
TAIL = 64  # bytes before a saved offset: they change when the transcript is rebuilt (Kiro, on resume)
MAX_TURNS = 10  # per report: one that starts on a long history (a forked session) must not send hundreds of events
# Every event carries all of these, zeros included, so a missing count never shows up as NULL.
COUNTS = (
    "ai_lines_added",
    "ai_lines_deleted",
    "shell_lines_added",
    "shell_lines_deleted",
    "edits_proposed",
    "edits_applied",
    "edits_rejected",
    "edits_user_modified",
    "commits",
    "committed_lines_added",
    "committed_lines_deleted",
    "prs",
)


def read_new_lines(path, offset):
    """Complete lines from byte offset on -> (lines, new_offset). A half-written last line waits."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    end = data.rfind(b"\n") + 1
    # Split on JSONL's \n only: splitlines() also breaks on U+2028, which is valid inside a JSON string.
    return data[:end].decode("utf-8", "replace").split("\n")[:-1], offset + end


def _ext(path):
    base = os.path.basename(path or "")
    return base.rsplit(".", 1)[-1].lower()[:10] if "." in base.lstrip(".") else "none"


def _session_tags(session, tokens):
    keys = ("turns", "turns_steered", "interrupts", "tool_rejections", "tool_calls", "subagents", "active_time_s")
    return {**{k: str(session.get(k, 0)) for k in keys}, **_token_tags(tokens)}


def _token_tags(tokens):
    if not counts_tokens(tokens):
        return {}
    total = Counter()
    for c in tokens.values():
        total.update(c)
    tags = dict(
        tokens_input=str(total["input_tokens"]),
        tokens_output=str(total["output_tokens"]),
        tokens_cache_read=str(total["cache_read_input_tokens"]),
        tokens_cache_creation=str(total["cache_creation_input_tokens"]),
    )
    if tokens:
        tags.update(
            model=max(tokens, key=lambda m: tokens[m]["output_tokens"]),
            model_breakdown=",".join(f"{m}:{c['output_tokens']}" for m, c in sorted(tokens.items())),
        )
    return tags


def build_payloads(
    repos,
    session,
    tokens,
    session_repo,
    session_branch="",
    session_id="",
    effort="",
    git=git,
    now_ms=None,
    turn=None,
):
    """One event per active repo. Session-wide counts and tokens go on one repo so they never double-count:
    the session folder's repo if it was active, else the busiest repo, else the session folder's repo."""
    urls = {}  # only repos with a remote can be joined to, so the primary is picked among those
    for r in {r for r, v in repos.items() if v.active()} | ({session_repo} if session_repo else set()):
        urls[r] = repo_url(r, git)
    active = {r: v for r, v in repos.items() if v.active() and urls.get(r)}
    primary = session_repo if session_repo in active else ""
    if not primary and active:
        primary = max(active, key=lambda r: active[r].counts["ai_lines_added"] + active[r].counts["shell_lines_added"])
    # A window with no turn, tool call, edit or token used (e.g. a SessionEnd right after a Stop) sends nothing.
    used = any(any(c.values()) for c in tokens.values())
    if not primary and urls.get(session_repo) and (used or session.get("turns") or session.get("tool_calls")):
        primary = session_repo
        active[primary] = Repo()

    payloads = []
    for repo, rp in active.items():
        url = urls[repo]
        who = identity(git, repo)
        # The transcript records the session folder's branch; other repos need git.
        branch = session_branch if repo == session_repo else git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        tags = {k: str(rp.counts[k]) for k in COUNTS}
        tags.update(tool=SOURCE, session_id=session_id, effort=effort, turn="" if turn is None else str(turn))
        lines = rp.counts["ai_lines_added"] + rp.counts["shell_lines_added"]  # also the event value
        tags["lines_added_total"] = str(lines)
        tags["files_touched"] = str(len(rp.files))
        if rp.files:
            exts = Counter(_ext(f) for f in sorted(rp.files))
            tags["file_types"] = ",".join(f"{e}:{n}" for e, n in exts.most_common(10))
        # Other repos get zeros, so sums stay right and no session column is NULL.
        ours = _session_tags(session, tokens)
        tags.update(ours if repo == primary else {k: "0" for k in ours if not k.startswith("model")})
        payloads.append(events.event(Metric.ACTIVITY, lines, now_ms or int(time.time() * 1000), url, who, branch, tags))
    return payloads


def build_turn_payloads(turns, folder, session_repo="", branch="", session_id="", effort="", git=git, now_ms=None):
    """One event per turn (value: its active seconds) and one per tool per turn (value: its calls). Both describe the
    session, not a repo, so they're sent even when the session folder has no remote, as long as the user is known."""
    url = repo_url(session_repo, git) if session_repo else ""
    who = identity(git, folder or ".")
    if not url and not who[0]:
        return []
    now_ms = now_ms or int(time.time() * 1000)
    common = {"tool": SOURCE, "session_id": session_id, "effort": effort}

    def event(metric, value, ms, turn, tags):
        tags = {**common, "turn": str(turn), **tags}
        return events.event(metric, value, min(ms or now_ms, now_ms), url, who, branch, tags)

    payloads = []
    for n, t in sorted(turns.items())[-MAX_TURNS:]:
        calls = Counter()
        for c in t.tools.values():
            calls.update(c)
        if t.worked or t.usage or calls or any(t.counts[k] for k in ("prompts", "interrupts", "compactions")):
            active = round(t.counts["active_ms"] / 1000)
            tags = {
                **{k: str(t.counts[k]) for k in ("prompts", "interrupts", "subagents")},
                **{f"tool_{k}": str(calls[k]) for k in CALL_COUNTS},
                "tool_calls": str(calls["calls"] - calls["typed"]),  # a skill the user typed isn't the agent's call
                **_token_tags(sum_tokens(t.usage.values())),
                "active_time_s": str(active),
                "duration_s": str(round((t.last_ms - t.first_ms) / 1000)),
            }
            if SOURCE != "kiro":  # its sessions don't record them
                tags["compactions"] = str(t.counts["compactions"])
            if counts_tokens(t.usage):
                tags["context_tokens"] = str(t.context_tokens)
            payloads.append(event(Metric.TURN, active, t.part_ms or t.seen_ms, n, tags))
        for tool, c in sorted(t.tools.items()):
            name, _, skill = tool.partition(":") if tool.startswith("Skill:") else (tool, "", "")
            tags = {"tool_name": name, "skill_name": skill, **{k: str(c[k]) for k in CALL_COUNTS}}
            tags["typed"] = str(c["typed"] or "")
            payloads.append(event(Metric.TOOL_USAGE, c["calls"], t.tool_ms.get(tool) or t.seen_ms, n, tags))
    return payloads


def _label(payload):
    """What the debug log calls this event."""
    tags, value = payload["tags"], payload["value"]
    if payload["metric_name"] == Metric.TOOL_USAGE:
        return f"tool usage ({tags.get('skill_name') or tags['tool_name']} x{value}, turn {tags['turn']})"
    if payload["metric_name"] == Metric.TURN:
        return f"turn {tags['turn']} ({value}s)"
    return f"activity ({tags['repo']}, +{value} lines)"


def subagent_transcripts(transcript):
    d = os.path.join(os.path.splitext(transcript)[0], "subagents")
    try:
        return sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".jsonl"))
    except OSError:
        return []


def _tail(path, offset):
    try:
        with open(path, "rb") as f:
            f.seek(max(0, offset - TAIL))
            return f.read(min(offset, TAIL)).hex()
    except OSError:
        return ""


def _turns_before(transcript, offset):
    """Typed prompts in the part already reported, for a session whose state predates turn counting."""
    turns = read = 0
    try:
        with open(transcript, "rb") as f:
            for line in f:
                read += len(line)
                if read > offset:
                    break
                try:
                    r = json.loads(line)
                    turns += r.get("type") == "user" and is_prompt(r, message(r).get("content"))
                except (ValueError, AttributeError):
                    continue
    except OSError:
        pass
    return turns


def _newest(items, limit):
    return dict(list(items.items())[-limit:])


def _collect_window(transcript, state_file):
    """Read the transcript lines since the last report, collect them, and save the new state
    -> (what collect returned, the carried context, the window's turns)."""
    try:
        with open(state_file) as f:
            state = json.load(f)
        offsets, calls = dict(state["offsets"]), dict(state["calls"])
        context, carried = dict(state.get("context") or {}), dict(state.get("turns") or {})
        tails, seen = dict(state.get("tails") or {}), dict(state.get("seen_ms") or {})
    except (OSError, ValueError, KeyError, TypeError):
        offsets, calls, context, carried, tails, seen = {}, {}, {}, {}, {}, {}
    if "turn" not in context:
        context["turn"] = _turns_before(transcript, offsets.get(transcript, 0))
    records = []
    for path in [transcript] + subagent_transcripts(transcript):
        offset, after = offsets.get(path, 0), 0
        if offset and path in tails and _tail(path, offset) != tails[path]:
            offset, after = 0, seen.get(path, 0)  # rebuilt: read it again, skipping what was already counted
        lines, offsets[path] = read_new_lines(path, offset)
        tails[path] = _tail(path, offsets[path])
        for line in lines:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            ms = epoch_ms(r.get("timestamp")) if isinstance(r, dict) else 0
            if after and ms <= after:
                continue
            after, seen[path] = 0, max(seen.get(path, 0), ms)
            records.append(r)
    turns = collect_turns(records, context["turn"], carried)
    collected = collect(records, make_repo_root(), calls, context, make_find_commits(context.setdefault("commits", [])))
    # Save state before reporting: a lost POST drops one window, a resent one would double-count it.
    # Calls still waiting for a result carry over; interrupted ones never settle, so keep only the newest.
    # mkstemp: a fresh O_EXCL file, so a link planted at a predictable name is never followed.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(state_file) or ".", prefix=os.path.basename(state_file) + ".")
    with os.fdopen(fd, "w") as f:
        carried = {
            "pending": _newest(carried["pending"], MAX_CARRIED_CALLS),
            "starts": carried["starts"][-MAX_CARRIED_TURNS:],
            "clocks": _newest(carried["clocks"], MAX_CARRIED_TURNS),
            "replies": _newest(carried["replies"], MAX_CARRIED_TURNS),
        }
        calls = _newest(calls, MAX_CARRIED_CALLS)
        context["commits"] = context["commits"][-MAX_CARRIED_COMMITS:]
        json.dump({"offsets": offsets, "calls": calls, "context": context, "turns": carried, "tails": tails, "seen_ms": seen}, f)
    os.replace(tmp, state_file)
    return collected, context, turns


def report(transcript, state_file, effort):
    """The events for what happened since the last report, as (label, payload) pairs."""
    # One report per session at a time: Stop and SessionEnd can overlap, and both would read the same offsets.
    with open(f"{state_file}.lock", "a") as lock:
        for _ in range(LOCK_TRIES):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(0.1)
        else:
            return []  # the other report is still running and will cover this window
        collected, context, turns = _collect_window(transcript, state_file)
    if collected.session_repo and collected.branch in ("", "HEAD"):  # the session started outside a repo
        collected = collected._replace(branch=git(collected.session_repo, "rev-parse", "--abbrev-ref", "HEAD"))
    now = int(time.time() * 1000)
    when = min(context["last_ms"] or now, now)  # when the work happened, not when it's sent
    payloads = build_payloads(*collected, effort, now_ms=when, turn=context["turn"])
    payloads += build_turn_payloads(turns, context["cwd"], *collected[3:], effort, now_ms=now)
    return [(_label(p), p) for p in events.spread(payloads)]


def main():
    if not org_settings.observability():
        return
    if not events.can_report("activity: "):
        return
    if not shutil.which("git"):
        return log("activity: skip: git not found")
    hook = Hook()
    if hook.event not in (HookEvent.STOP, HookEvent.SESSION_END):
        return
    if not hook.has_transcript:
        return log(f"{hook.event}: activity: skip: no readable transcript")
    if not hooklib.state_dir():
        return
    found = report(hook.transcript, hook.state_file(".activity"), hook.effort)
    if not found:
        log(f"{hook.event}: activity: nothing new to report")
    events.send(found, hook.event)


if __name__ == "__main__":
    hooklib.run(main)
