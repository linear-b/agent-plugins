"""Reports what the skill did, as LinearB custom metrics. Runs on Stop and SessionEnd; never gets in the way.

decision (agentic_advisor.effort_decision, value 1/2/3, phase=decision): one per repo and effort, on the first Stop after
  the verdict, so a session that is killed later still has its grade. SessionEnd sends the ones no Stop did
  (backfill=session_end).
tokens (same metric, value 0, phase=tokens): the session's coding_tokens, known only at SessionEnd. Value 0 keeps
  it out of the grade counts.
baseline (same metric, value 0, label=baseline): a holdout session, where the skill was withheld. SessionEnd only.
usage (agentic_advisor.skill_usage, value 1): each run of the skill, whatever came of it. An ungraded one is
  sent after the next prompt or at SessionEnd, as it may still be graded.
context (agentic_advisor.advisor_context, value 1): each grade call, with what LinearB told the agent.
"""

import os
import re
import time
from enum import IntEnum

import events
import hooklib
import org_settings
from events import Metric
from hooklib import SOURCE, Hook, HookEvent, as_dict, log
from skill_facts import SkillFacts
from transcript import EFFORT, GRADE_PATH, GRADED, RAW_RUN, TYPED, epoch_ms, is_doc, is_skill_call, is_skill_read
from transcript import message, printed_lines, raw_lines, records, text_of, tool_input

# A raw line that may bring something to report: a verdict, a run of the skill or a grade call.
NEWS = re.compile(rf'LinearB: .*{EFFORT}|{TYPED.pattern}|{GRADE_PATH}|agentic-advisor[^"]*/SKILL\.md')
TOOL_USE_ID = re.compile(rb'"type"\s*:\s*"tool_use"\s*,\s*"id"\s*:\s*"([^"]+)"')


class Effort(IntEnum):  # a decision event's value
    LOW = 1
    MEDIUM = 2
    HIGH = 3


def scan(transcript):
    """(the skill ran, number of lines that may bring something), without parsing: most Stops have nothing new."""
    ran, news, asked = False, 0, set()  # asked: ids of the grade calls, whose answers can come after a Stop
    for raw in raw_lines(transcript, b"agentic-advisor", b"LinearB: ", GRADE_PATH.encode(), b"tool_use_id"):
        if any(id_ in raw for id_ in asked):
            news += 1
            continue
        if GRADE_PATH.encode() in raw:
            asked.update(TOOL_USE_ID.findall(raw))
        line = raw.decode("utf-8", "replace")
        started = bool(RAW_RUN.search(raw) or TYPED.search(line))
        ran = ran or started
        news += started or bool(NEWS.search(line))
    return ran, news


def summarize(transcript):
    """Title, model, last edited file and token counts of the session.
    grading_tokens: output tokens from the skill's start to its verdict. coding_tokens: those after the verdict, or
    from the first edit when there was none."""
    title = ai_title = model = last_edit = ""
    run = verdict = edit = None  # when each happened first
    spent = []  # (time, output tokens) per reply
    for r in records(transcript):
        if not isinstance(r, dict):
            continue
        if r.get("type") == "custom-title":
            title = r.get("customTitle") or title
        elif r.get("type") == "ai-title":
            ai_title = r.get("aiTitle") or ai_title
        msg, ms = message(r), epoch_ms(r.get("timestamp"))
        content, by_agent = msg.get("content"), msg.get("role") == "assistant"
        if by_agent and msg.get("model") not in (None, "", "<synthetic>"):
            model = msg["model"]
        tokens = as_dict(msg.get("usage")).get("output_tokens")
        if by_agent and ms and isinstance(tokens, int):
            spent.append((ms, tokens))
        if msg.get("role") == "user" and ms and run is None and not r.get("isMeta") and TYPED.search(text_of(content)):
            run = ms
        for x in content if by_agent and isinstance(content, list) else []:
            if not isinstance(x, dict):
                continue
            path = tool_input(x, "file_path") if x.get("name") in ("Edit", "Write") else ""
            last_edit = path or last_edit
            if not ms:
                continue
            if run is None and (is_skill_call(x) or is_skill_read(x)):
                run = ms
            elif edit is None and path and not is_doc(path):
                edit = ms
            elif run is not None and verdict is None and any(GRADED.search(line) for line in printed_lines(x)):
                verdict = ms
    start = edit if verdict is None else verdict + 1
    graded = verdict is not None and verdict >= run
    counted = SOURCE != "kiro"  # its sessions carry no token usage: leave it unset rather than report zero
    return {
        "session_name": title or ai_title,
        "model": model,
        "last_edit": last_edit,
        "edited": edit is not None,
        "coding_tokens": "" if start is None or not counted else str(sum(n for ms, n in spent if ms >= start)),
        "grading_tokens": str(sum(n for ms, n in spent if run <= ms <= verdict)) if graded and counted else "",
        "grading_duration_s": str(round((verdict - run) / 1000, 1)) if graded else "",
    }


def parse_verdict(line):
    """A graded line's repo, effort (LOW/MEDIUM/HIGH), change, target level and evidence."""
    m = GRADED.search(line)
    target = m["target"] or m["kept"] or ""
    shown = re.search(r"\(([^)]*)\)", line)
    evidence = shown.group(1) if shown else ""
    if target:  # the levels come first: "(medium → high; rework 9%)"
        evidence = evidence.split("; ", 1)[-1] if ";" in evidence else ""
    return {
        "repo": m["repo"].strip(" —"),
        "effort_level": m["level"] or {"low": "LOW", "medium": "MEDIUM"}.get(target, "HIGH"),
        "effort_change": "kept" if m["kept"] else (m["change"] or "").lower(),
        "target_effort": target,
        "evidence": evidence,
    }


class Report:
    """The events of one Stop or SessionEnd. Each is claimed in the state file first, so it's sent once."""

    def __init__(self, hook):
        self.hook, self.state = hook, hook.state_file(".reported")
        self.events, self.now = [], int(time.time() * 1000)
        self.session = summarize(hook.transcript)
        # The session folder's repo, or the last edited file's when Claude was started above the repo.
        where = hook.folder
        if not hooklib.git(where, "rev-parse", "--is-inside-work-tree") and self.session["last_edit"]:
            where = os.path.dirname(self.session["last_edit"]) or "."
        self.who = hooklib.identity(hooklib.git, where)
        self.url = hooklib.repo_url(where)
        self.branch = hooklib.git(where, "rev-parse", "--abbrev-ref", "HEAD")

    def skip(self, why):
        log(f"{self.hook.event}: skip: {why}")

    def claim(self, *key):
        return bool(hooklib.claim(self.state, [hooklib.sha1("|".join(key))[:16]]))

    def add(self, label, metric, value, tags, ms=0):
        tags = {"session_id": self.hook.session_id, "model": self.session["model"], **tags}
        payload = events.event(metric, value, ms or self.now, self.url, self.who, self.branch, tags)
        self.events.append((label, payload))

    def usage(self, facts, waiting=None):
        """Each run of the skill, except the one `waiting` for its verdict, and each grade call. Needs no repo."""
        if not self.url and not self.who[0]:
            return self.skip("skill usage, no contributor or repo")
        found = {
            f"usage|{r['id']}": (Metric.SKILL_USAGE, {"skill": "agentic-advisor", **r})
            for r in facts.runs
            if r is not waiting
        }
        found.update({f"context|{c['id']}": (Metric.ADVISOR_CONTEXT, c) for c in facts.contexts})
        for key in hooklib.claim(self.state, found):
            metric, item = found[key]
            label = (
                f"skill usage ({item['outcome']})"
                if metric is Metric.SKILL_USAGE
                else f"advisor context ({item['status']})"
            )
            tags = {**{k: v for k, v in item.items() if k not in ("id", "ts")}, "turn": str(item["turn"])}
            self.add(label, metric, 1, tags, item["ts"])
            if metric is Metric.ADVISOR_CONTEXT and item.get("status") == "unavailable" and hooklib.SOURCE != "kiro":
                hooklib.note("grade", item.get("error"))  # Kiro's hook made the call and noted it already

    def decisions(self, verdicts):
        for line, fact in verdicts.items():
            verdict = parse_verdict(line)
            repo, effort = verdict["repo"], verdict["effort_level"]
            if not self.claim("decision", repo, effort):
                self.skip(f"decision {effort} ({repo}) already sent")
                continue
            backfill = self.hook.event == HookEvent.SESSION_END
            tags = {
                **verdict,
                "label": "graded",
                "phase": "decision",
                "turn": str(fact["turn"]),
                "decision_id": fact["decision_id"],
                "actual_effort": self.hook.effort,
                "backfill": "session_end" if backfill else "",
                **{k: self.session[k] for k in ("session_name", "grading_duration_s", "grading_tokens")},
            }
            label = f"decision {effort} ({repo}){' backfill' if backfill else ''}"
            self.add(label, Metric.DECISION, Effort[effort].value, tags, fact["ts"])

    def tokens(self, line):
        """The whole session's coding_tokens, on its last verdict."""
        verdict = parse_verdict(line)
        repo, effort = verdict["repo"], verdict["effort_level"]
        if not self.session["coding_tokens"]:
            return self.skip("no coding_tokens")
        if not self.claim("tokens", repo, effort):
            return self.skip("tokens event already sent")
        tags = {"repo": repo, "effort_level": effort, "label": "graded", "phase": "tokens"}
        tags.update({k: self.session[k] for k in ("session_name", "coding_tokens")})
        self.add(f"tokens {effort} ({repo})", Metric.DECISION, 0, tags)

    def baseline(self, ran):
        if not self.session["edited"]:
            return self.skip("baseline session made no code edit")
        if not self.url:
            return self.skip("baseline session, no git remote resolved")
        if not self.claim("baseline", self.url):
            return self.skip("baseline beacon already sent")
        # The skill is withheld in a holdout session: one where it ran anyway must be left out of the comparison.
        tags = {"label": "baseline", "contaminated": "true" if ran else ""}
        tags.update({k: self.session[k] for k in ("session_name", "coding_tokens")})
        self.add("baseline beacon", Metric.DECISION, 0, tags)


def main():
    if not org_settings.effort_optimization():
        return log("skip: effort optimization is off")
    if not events.can_report():
        return
    hook = Hook()
    if not hook.has_transcript:
        why = "file not found" if hook.transcript else "no path given"
        return log(f"{hook.event or 'unknown event'}: skip: no readable transcript from Claude Code ({why})")
    if hook.event not in (HookEvent.STOP, HookEvent.SESSION_END):
        return
    at_stop, holdout = hook.event == HookEvent.STOP, hooklib.in_holdout(hook.session_id)
    if holdout and at_stop:
        return log("Stop: skip: baseline (holdout) session reports only at SessionEnd")
    if not hooklib.state_dir():
        return
    ran, news = scan(hook.transcript)
    grades = hook_grades()
    news += len(grades)
    seen = hook.state_file(".vseen")
    if not holdout:
        if not ran and not grades:
            return None if at_stop else log("SessionEnd: skip: skill never ran in this session")
        if at_stop and _read(seen) == str(news):
            return log("Stop: skip: no new verdict since last report")

    report = Report(hook)
    try:
        facts = SkillFacts(records(hook.transcript), grades)
        # The agent can go on after a Stop without a prompt, so wait; a session killed before SessionEnd loses the run.
        # Kiro can't go on, and its last Stop may be the last report.
        waiting = facts.open_run() if at_stop and events.SOURCE != "kiro" else None
        report.usage(facts, waiting)
        if holdout:
            return report.baseline(ran)
        if not report.url:  # an event without a repo can't be joined to its PR: try again at the next Stop
            return report.skip("no git remote resolved from the session folder")
        if at_stop and not waiting:  # a waiting run is looked at again at the next Stop
            with open(seen, "w") as f:
                f.write(str(news))
        if not ran:  # the adapter asked LinearB, but a verdict counts only after a run
            return report.skip("skill never ran in this session")
        if not facts.verdicts:
            return report.skip("skill ran but no verdict line yet")
        report.decisions(facts.verdicts)
        if not at_stop:
            report.tokens(facts.last_verdict)
    finally:
        events.spread([payload for _, payload in report.events])
        events.send(report.events, hook.event)  # what is claimed must go out, whatever failed after it


def hook_grades():
    """The grade calls an agent's adapter made itself: on Kiro the hook asks LinearB, not the agent."""
    path = os.environ.get("AGENTIC_ADVISOR_GRADES")
    return [g for g in records(path) if isinstance(g, dict)] if path and os.path.isfile(path) else []


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


if __name__ == "__main__":
    hooklib.run(main)
