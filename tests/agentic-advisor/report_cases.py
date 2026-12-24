"""The events of the report and activity hooks, end to end with a stubbed curl. Run directly with python3."""

import hashlib
import json
import os
import shutil
import subprocess
import time

import mini_pytest as pytest  # first: it puts the hooks on sys.path
import events as events_module
import skill_facts

HOOKS = pytest.HOOKS
SKILL = "agentic-advisor:agentic-advisor"
HIGH = "> LinearB: widgets — Raised effort (medium → high; rework 9%) — small steps"
LOW = "> LinearB: widgets — Reduced effort (medium → low; calm)"
SKIPPED = "> LinearB: widgets — skipped (not a code task)"

STUB = """#!/usr/bin/env bash
while [ $# -gt 0 ]; do
  case "$1" in --data-binary) t="$(mktemp "{out}/tmp.XXXXXX")"; cat "${{2#@}}" > "$t"; mv "$t" "{out}/call.${{t##*.}}"; shift ;; esac
  shift
done
cat >/dev/null
"""


@pytest.fixture
def box(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "dev@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:acme/widgets.git"], check=True)
    (tmp_path / "bin").mkdir()
    (tmp_path / "out").mkdir()
    curl = tmp_path / "bin" / "curl"
    curl.write_text(STUB.format(out=tmp_path / "out"))
    curl.chmod(0o755)
    transcript = tmp_path / "t.jsonl"
    with transcript.open("w") as f:
        for name in ("src/a.py", "src/b.py"):
            res = {"type": "create", "filePath": str(repo / name), "content": "x\ny\n", "structuredPatch": []}
            f.write(json.dumps({"type": "user", "cwd": str(repo), "toolUseResult": res}) + "\n")
    env = {
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "LINEARB_API_TOKEN": "test-token",
        "LINEARB_API_URL": "http://127.0.0.1:9",  # nothing listens there, should a test ever reach the real curl
        "LINEARB_AGENTIC_ADVISOR_MODES": "observability",
    }
    return {"tmp": tmp_path, "repo": repo, "transcript": transcript, "env": env}


def calls(box, expect):
    out = box["tmp"] / "out"
    for _ in range(25 if expect else 3):  # curl runs detached; a wrong POST would still arrive
        found = sorted(out.glob("call.*"))
        if len(found) >= max(expect, 1):
            break
        time.sleep(0.2)
    return [json.loads(p.read_text()) for p in sorted(out.glob("call.*"))]


def user(content, second, **extra):
    stamp = f"2026-12-07T10:00:{second:02}.250Z"
    return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": content}, **extra}


def assistant(second, *blocks):
    stamp = f"2026-12-07T10:00:{second:02}.250Z"
    return {"type": "assistant", "timestamp": stamp, "message": {"role": "assistant", "content": list(blocks)}}


def use(id_, name, **inp):
    return {"type": "tool_use", "id": id_, "name": name, "input": inp}


def graded(second, id_, repo="widgets"):
    text = json.dumps({"decision_id": id_, "repo": repo, "grade": "HIGH"}, separators=(",", ":"))
    return user([{"type": "tool_result", "tool_use_id": "g", "content": text}], second)


def say(line, second):
    return assistant(second, use(f"v{second}", "Bash", command=f"printf '%s\\n' '{line}'"))


def write(box, *records):
    box["transcript"].write_text("".join(json.dumps(r) + "\n" for r in records))


def run(box, event="Stop", hook="report"):
    payload = {"hook_event_name": event, "session_id": "s1", "cwd": str(box["repo"])}
    payload["transcript_path"] = str(box["transcript"])
    command = ["bash", str(HOOKS / "run.sh"), hook]
    out = subprocess.run(command, input=json.dumps(payload), env=box["env"], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout == "", out.stderr


def events(box, expect, metric):
    found = [e for e in calls(box, expect) if e["metric_name"] == f"agentic_advisor.{metric}"]
    return sorted(found, key=lambda e: e["timestamp"])


AT = 1796637600250  # 2026-12-07T10:00:00.250Z


def test_the_decision_carries_the_session_turn_time_and_decision_id(box):
    write(
        box,
        user("hello", 0),
        user("fix the bug", 5),
        assistant(6, use("k1", "Skill", skill=SKILL)),
        graded(7, "d_other", "gadgets"),
        graded(8, "d_abc"),
        say(HIGH, 9),
        user("now something else", 20),
    )
    run(box)
    [decision] = events(box, 2, "effort_decision")
    tags = decision["tags"]
    assert decision["timestamp"] == AT + 9000  # when it was printed, not sent
    assert (tags["session_id"], tags["turn"], tags["decision_id"]) == ("s1", "2", "d_abc")
    [usage] = events(box, 2, "skill_usage")
    assert usage["value"] == 1 and usage["timestamp"] == AT + 6000
    expected = {"outcome": "graded", "started_by": "model", "turn": "2", "decision_id": "d_abc", "session_id": "s1"}
    assert expected.items() <= usage["tags"].items()
    assert len({tags["event_uuid"], usage["tags"]["event_uuid"]}) == 2


def test_a_new_task_does_not_inherit_the_previous_decision_id(box):
    write(
        box,
        user("fix it", 0),
        assistant(1, use("k1", "Skill", skill=SKILL)),
        graded(2, "d_abc"),
        say(HIGH, 3),
        user("next task", 10),
        say(LOW, 12),
    )
    run(box)
    first, second = events(box, 3, "effort_decision")
    assert first["tags"]["decision_id"] == "d_abc" and first["tags"]["turn"] == "1"
    assert "decision_id" not in second["tags"] and second["tags"]["turn"] == "2"


@pytest.mark.parametrize(
    ("after", "outcome"),
    [([say(SKIPPED, 3)], "skipped"), ([assistant(3, {"type": "text", "text": "Hi"})], "no_verdict")],
)
def test_a_run_without_a_grade_is_still_reported_once(box, after, outcome):
    write(box, user("explain this", 0), assistant(1, use("k1", "Skill", skill=SKILL)), *after)
    run(box)
    run(box)
    run(box, "SessionEnd")
    [usage] = calls(box, 1)
    assert usage["metric_name"] == "agentic_advisor.skill_usage" and usage["tags"]["outcome"] == outcome


@pytest.mark.parametrize("before", [[], [say(SKIPPED, 1)]])
def test_a_run_graded_after_a_stop_is_reported_once_as_graded(box, before):
    start = [user("fix", 0), assistant(1, use("k1", "Skill", skill=SKILL)), *before]
    write(box, *start)
    run(box)
    assert calls(box, 0) == []  # it may still get a verdict
    write(box, *start, user("<task-notification>done</task-notification>", 2), say(HIGH, 3))
    run(box)
    run(box, "SessionEnd")
    assert [u["tags"]["outcome"] for u in events(box, 2, "skill_usage")] == ["graded"]


def test_kiro_reports_an_ungraded_run_at_its_stop(box):
    box["env"]["AGENTIC_ADVISOR_SOURCE"] = "kiro"
    write(box, user("explain", 0), assistant(1, use("k1", "Skill", skill=SKILL)))
    run(box)
    assert [u["tags"]["outcome"] for u in events(box, 1, "skill_usage")] == ["no_verdict"]


def test_a_run_without_a_grade_is_reported_after_the_next_prompt(box):
    start = [user("explain", 0), assistant(1, use("k1", "Skill", skill=SKILL))]
    write(box, *start)
    run(box)
    write(box, *start, user("thanks", 5))
    run(box)
    assert [u["tags"]["outcome"] for u in events(box, 1, "skill_usage")] == ["no_verdict"]


def test_each_run_counts_and_a_typed_command_is_the_users(box):
    typed = f"<command-message>x</command-message>\n<command-name>/{SKILL}</command-name>"
    first = [user(typed, 0, uuid="u1"), user("SKILL.md text", 0, isMeta=True), say(HIGH, 2)]
    write(box, *first)
    run(box)
    assert len(events(box, 2, "skill_usage")) == 1
    write(box, *first, user("again", 5), assistant(6, use("k2", "Skill", skill=SKILL)), say(SKIPPED, 7))
    run(box, "SessionEnd")
    usages = events(box, 3, "skill_usage")
    assert [u["tags"]["started_by"] for u in usages] == ["user", "model"]
    assert [u["tags"]["outcome"] for u in usages] == ["graded", "skipped"]


def test_nothing_is_sent_without_a_skill_run_or_with_telemetry_off(box):
    write(box, user("fix", 0), say(HIGH, 1))
    run(box)
    write(box, user("fix", 0), assistant(1, use("k1", "Skill", skill=SKILL)), say(HIGH, 2))
    box["env"]["LINEARB_TELEMETRY"] = "0"
    run(box)
    assert calls(box, 0) == []


def test_usage_is_reported_outside_a_repo(box):
    write(box, user("explain", 0), assistant(1, use("k1", "Skill", skill=SKILL)))
    subprocess.run(["git", "-C", str(box["repo"]), "remote", "remove", "origin"], check=True)
    run(box, "SessionEnd")
    [usage] = calls(box, 1)
    assert usage["entity"] == {"contributor_email": "dev@example.com"}


def test_without_python_nothing_is_sent_and_the_log_says_why(box):
    bin_ = box["tmp"] / "nopython"
    bin_.mkdir()
    for tool in ("bash", "dirname", "mkdir", "date", "chmod"):
        (bin_ / tool).symlink_to(shutil.which(tool))
    write(box, user("fix", 0), assistant(1, use("k1", "Skill", skill=SKILL)), say(HIGH, 2))
    box["env"]["PATH"] = str(bin_)
    run(box)
    assert calls(box, 0) == []
    assert "python3 is missing or failed" in (box["tmp"] / "cache/agentic-advisor/report.log").read_text()


def test_the_log_without_python_is_private_and_never_follows_a_link(box):
    broken = box["tmp"] / "bin" / "python3"
    broken.write_text("#!/bin/sh\nexit 2\n")
    broken.chmod(0o755)
    folder = box["tmp"] / "cache/agentic-advisor"
    folder.mkdir(parents=True)
    folder.chmod(0o777)
    log, victim = folder / "report.log", box["tmp"] / "victim"
    log.write_text("")
    log.chmod(0o666)
    run(box)
    assert "python3 is missing" in log.read_text()
    assert (folder.stat().st_mode & 0o777, log.stat().st_mode & 0o777) == (0o700, 0o600)

    log.unlink()
    victim.write_text("")
    log.symlink_to(victim)
    run(box)
    assert victim.read_text() == ""


@pytest.mark.parametrize("hook", ["report", "coding_activity", "trigger", "no_such_hook"])
def test_a_hook_that_crashes_stays_out_of_the_way(box, hook):
    broken = box["tmp"] / "bin" / "python3"
    broken.write_text("#!/bin/sh\necho oops >&2\nexit 2\n")  # exit 2 would block the user's prompt
    broken.chmod(0o755)
    run(box, hook=hook)
    log = box["tmp"] / "cache/agentic-advisor/report.log"
    assert log.exists() == (hook == "report")
    box["env"]["LINEARB_DEBUG"] = "off"
    log.unlink(missing_ok=True)
    run(box, hook=hook)
    assert not log.exists()


def test_every_verdict_of_one_printf_is_reported(box):
    both = f"printf '%s\\n' '{HIGH}' \\\n  '{LOW.replace('widgets', 'gadgets')}'"
    write(
        box, user("fix", 0), assistant(1, use("k1", "Skill", skill=SKILL)), assistant(2, use("v", "Bash", command=both))
    )
    run(box)
    decisions = events(box, 3, "effort_decision")
    assert {e["tags"]["repo"]: e["tags"]["effort_level"] for e in decisions} == {"widgets": "HIGH", "gadgets": "LOW"}
    assert len({e["timestamp"] for e in decisions}) == 2  # LinearB keeps one row per metric and time


def test_an_event_that_could_not_be_sent_is_logged(tmp_path, monkeypatch):
    def fail(payload):
        raise OSError("no curl")

    said = tmp_path / "said"
    monkeypatch.setattr(events_module, "_post", fail)
    monkeypatch.setattr(events_module, "log", said.write_text)
    events_module.send([("turn 1", {})], "Stop")
    for _ in range(25):
        if said.exists():
            break
        time.sleep(0.2)
    assert said.read_text() == "Stop: error: OSError, could not send turn 1"


def test_a_refused_event_is_logged_without_the_token_or_emails(box):
    curl = box["tmp"] / "bin" / "curl"
    curl.write_text("#!/bin/sh\ncat\nprintf ' for dev@example.com\\n401'\n")  # echoes the key it got on stdin
    write(box, user("explain", 0), assistant(1, use("k1", "Skill", skill=SKILL)))
    run(box, "SessionEnd")
    log = box["tmp"] / "cache/agentic-advisor/report.log"
    for _ in range(25):
        if "HTTP 401" in log.read_text() if log.exists() else False:
            break
        time.sleep(0.2)
    said = log.read_text()
    assert "HTTP 401" in said and "x-api-key: <token> for <email>" in said
    assert "test-token" not in said and "dev@example.com" not in said


def test_keys_written_by_the_bash_hooks_still_count_as_sent(box):
    write(box, user("fix", 0), assistant(1, use("k1", "Skill", skill=SKILL)), say(HIGH, 2))
    folder = box["tmp"] / "cache" / "agentic-advisor"
    folder.mkdir(parents=True)
    key = hashlib.sha1(b"decision|widgets|HIGH").hexdigest()[:16]
    (folder / "s1.reported").write_text(f"{key} 123.456\nusage|k1\n")
    run(box)
    assert calls(box, 0) == []


def test_both_events_agree_on_the_turn(box):
    edit = {"type": "create", "filePath": str(box["repo"] / "a.py"), "content": "x\n", "structuredPatch": []}
    done = user(
        [{"type": "tool_result", "tool_use_id": "e", "content": "ok"}], 30, cwd=str(box["repo"]), toolUseResult=edit
    )
    write(
        box,
        user("<command-name>/clear</command-name>", 0),
        user("one", 1),
        user("two", 5),
        assistant(6, use("k1", "Skill", skill=SKILL)),
        say(HIGH, 7),
        done,
    )
    run(box)
    run(box, hook="coding_activity")
    [activity] = events(box, 3, "coding_activity")
    [decision] = events(box, 3, "effort_decision")
    assert activity["tags"]["turn"] == decision["tags"]["turn"] == "2"
    assert activity["timestamp"] == AT + 30_000


def test_only_the_plugins_own_skill_file_counts_as_a_run(box):
    checkout = "/work/plugins/agentic-advisor/skills/agentic-advisor/SKILL.md"
    first = [user("edit the skill docs", 0), assistant(1, use("r1", "Read", file_path=checkout))]
    write(box, *first)
    run(box)
    assert calls(box, 0) == []
    own = HOOKS.parent / "skills" / "agentic-advisor" / "SKILL.md"
    assert own.is_file()
    write(box, *first, user("fix it", 5), assistant(6, use("r2", "Read", file_path=str(own))), say(SKIPPED, 7))
    run(box, "SessionEnd")
    [usage] = calls(box, 1)
    assert usage["tags"]["outcome"] == "skipped" and usage["tags"]["started_by"] == "model"


def test_each_verdict_finds_its_grade_whatever_the_field_order(box):
    answers = [{"repo": "widgets", "decision_id": "d_w"}, {"decision_id": "d_g", "grade": "LOW", "repo": "gadgets"}]
    said = [{"type": "tool_result", "tool_use_id": f"g{i}", "content": json.dumps(a)} for i, a in enumerate(answers)]
    write(box, user("fix", 0), assistant(1, use("k1", "Skill", skill=SKILL)), user(said, 2), say(HIGH, 3), say(LOW.replace("widgets", "gadgets"), 4))
    run(box)
    sent = {e["tags"]["repo"]: e["tags"].get("decision_id") for e in events(box, 3, "effort_decision")}
    assert sent == {"widgets": "d_w", "gadgets": "d_g"}


def test_a_typed_run_does_not_inherit_the_previous_decision_id(box):
    write(
        box,
        user("fix it", 0),
        assistant(1, use("k1", "Skill", skill=SKILL)),
        graded(2, "d_abc"),
        say(HIGH, 3),
        user(f"<command-name>/{SKILL}</command-name>", 10, uuid="u1"),
        say(LOW, 12),
    )
    run(box)
    first, second = events(box, 4, "effort_decision")
    assert first["tags"]["decision_id"] == "d_abc" and "decision_id" not in second["tags"]
    assert ["decision_id" in u["tags"] for u in events(box, 4, "skill_usage")] == [True, False]


def test_a_grade_of_another_repo_is_never_used(box):
    unnamed = user([{"type": "tool_result", "tool_use_id": "g", "content": '{"decision_id":"d_x","repo":null}'}], 3)
    start = [user("fix it", 0), assistant(1, use("k1", "Skill", skill=SKILL))]
    write(box, *start, graded(2, "d_abc"), unnamed, say(HIGH, 4), say(LOW.replace("widgets", "gadgets"), 5))
    run(box)
    widgets, gadgets = events(box, 3, "effort_decision")
    assert widgets["tags"]["decision_id"] == "d_abc" and "decision_id" not in gadgets["tags"]


def test_a_grade_without_a_repo_name_is_used_when_it_is_the_only_one(box):
    unnamed = user([{"type": "tool_result", "tool_use_id": "g", "content": '{"decision_id":"d_x","repo":null}'}], 2)
    write(box, user("fix it", 0), assistant(1, use("k1", "Skill", skill=SKILL)), unnamed, say(HIGH, 3))
    run(box)
    [decision] = events(box, 2, "effort_decision")
    assert decision["tags"]["decision_id"] == "d_x"


def test_another_slash_command_drops_the_previous_grade(box):
    start = [user("fix it", 0), assistant(1, use("k1", "Skill", skill=SKILL)), graded(2, "d_abc"), say(HIGH, 3)]
    write(box, *start, user("<command-name>/deploy</command-name>", 10), say(LOW, 12))
    run(box)
    _, second = events(box, 3, "effort_decision")
    assert "decision_id" not in second["tags"]


def spend(second, tokens, *blocks):
    record = assistant(second, *blocks)
    record["message"]["usage"] = {"output_tokens": tokens}
    return record


def test_tokens_of_a_typed_run_count_from_the_verdict(box):
    write(
        box,
        user(f"<command-name>/{SKILL}</command-name>", 0, uuid="u1"),
        say(HIGH, 2),
        spend(3, 1000, {"type": "text", "text": "planning"}),
        spend(4, 7, use("e1", "Edit", file_path="/x/a.py")),
    )
    run(box, "SessionEnd")
    [tokens] = [e for e in events(box, 3, "effort_decision") if e["tags"].get("phase") == "tokens"]
    assert tokens["tags"]["coding_tokens"] == "1007"
    assert tokens["tags"]["session_id"] == "s1" and tokens["tags"]["event_uuid"]


def test_a_holdout_session_reports_a_typed_run_and_is_marked_contaminated(box):
    box["env"]["LINEARB_BASELINE_HOLDOUT_PCT"] = "100"
    typed = user(f"<command-name>/{SKILL}</command-name>", 0, uuid="u1")
    write(box, typed, assistant(4, use("e1", "Edit", file_path="/x/a.py")))
    run(box, "SessionEnd")
    [usage] = events(box, 2, "skill_usage")
    [beacon] = events(box, 2, "effort_decision")
    assert usage["tags"]["started_by"] == "user" and beacon["tags"]["contaminated"] == "true"
    assert beacon["tags"]["session_id"] == "s1" and beacon["tags"]["event_uuid"] != usage["tags"]["event_uuid"]


def test_a_malformed_verdict_is_not_a_graded_run(box):
    bad = HIGH.replace("medium → high", "Medium → High")
    write(box, user("fix it", 0), assistant(1, use("k1", "Skill", skill=SKILL)), say(bad, 2))
    run(box, "SessionEnd")
    [usage] = calls(box, 1)
    assert usage["tags"]["outcome"] == "no_verdict"


def overlap(box):
    payload = {"session_id": "s1", "cwd": str(box["repo"]), "transcript_path": str(box["transcript"])}
    hook = ["bash", str(HOOKS / "run.sh"), "report"]
    both = [subprocess.Popen(hook, stdin=subprocess.PIPE, env=box["env"], text=True) for _ in range(2)]
    for p, event in zip(both, ("Stop", "SessionEnd")):
        p.stdin.write(json.dumps({**payload, "hook_event_name": event}))
        p.stdin.close()
    assert [p.wait(30) for p in both] == [0, 0]


def test_overlapping_reports_send_a_run_once(box):
    runs = [assistant(s, use(f"k{s}", "Skill", skill=SKILL)) for s in range(1, 9)]
    write(box, user("explain", 0), *runs)
    overlap(box)
    calls(box, 8)
    assert len(calls(box, 99)) == 8  # waits out any late duplicate


def test_overlapping_reports_send_a_grade_once(box):
    lines = [say(HIGH.replace("widgets", f"repo{n}"), n + 2) for n in range(6)]
    write(box, user("fix it", 0), assistant(1, use("k1", "Skill", skill=SKILL)), *lines)
    overlap(box)
    calls(box, 99)  # waits out any late duplicate
    sent = [e["tags"]["repo"] for e in events(box, 1, "effort_decision") if e["tags"]["phase"] == "decision"]
    assert sorted(sent) == [f"repo{n}" for n in range(6)]


def test_a_slash_command_ends_the_previous_run(box):
    own = str(HOOKS.parent / "skills" / "agentic-advisor" / "SKILL.md")
    write(
        box,
        user("explain", 0),
        assistant(1, use("k1", "Skill", skill=SKILL)),
        say(SKIPPED, 2),
        user("<command-name>/deploy</command-name>", 5),
        assistant(6, use("r1", "Read", file_path=own)),
        say(HIGH, 7),
    )
    run(box)
    assert [u["tags"]["outcome"] for u in events(box, 3, "skill_usage")] == ["skipped", "graded"]


CALL = 'curl -fsS -X POST "$LB/api/v1/agentic-advisor/grade" -d "$body" | jq -c .'
EVIDENCE = (
    "rework 8.2%, 0 unreviewed merges; 3 org incidents in 30 days, MTTR 2.0h; ticket ABC-12: high bug; "
    "a.py: 4 commits/yr, 9 lines removed and 1 fix commits in 90d, your file"
)


def answer(second, id_, text, **extra):
    return user([{"type": "tool_result", "tool_use_id": id_, "content": text, **extra}], second)


def contexts(box, *records, expect=2):
    write(box, user("fix it", 0), assistant(1, use("k1", "Skill", skill=SKILL)), *records)
    run(box)
    run(box, "SessionEnd")
    return events(box, expect, "advisor_context")


def test_what_linearb_said_is_reported_once(box):
    said = json.dumps({"decision_id": "d_abc", "repo": "widgets", "grade": "HIGH", "evidence": EVIDENCE}, indent=1)
    [event] = contexts(
        box,
        assistant(2, use("g1", "Bash", command=CALL)),
        answer(4, "g1", "enabled= effort={}\n" + said),
        say(HIGH, 5),
        expect=4,
    )
    assert event["value"] == 1 and event["timestamp"] == AT + 4000
    expected = {"status": "received", "decision_id": "d_abc", "grade": "HIGH", "repo": "widgets", "turn": "1"}
    assert {**expected, "session_id": "s1", "evidence": EVIDENCE}.items() <= event["tags"].items()
    [decision] = [e for e in events(box, 4, "effort_decision") if e["tags"]["phase"] == "decision"]
    assert decision["tags"]["decision_id"] == event["tags"]["decision_id"]


def test_a_failed_grade_call_is_reported_as_unavailable(box):
    error = "Exit code 22\ncurl: (22) The requested URL returned error: 401"
    [event] = contexts(box, assistant(2, use("g1", "Bash", command=CALL)), answer(3, "g1", error, is_error=True))
    assert {"status": "unavailable", "error": "http_401"}.items() <= event["tags"].items()
    assert "grade" not in event["tags"] and "evidence" not in event["tags"]
    queued = box["tmp"] / "cache" / "agentic-advisor" / "health.claude-code.errors"
    assert queued.read_text() == "grade http_401\n"  # for the health report


@pytest.mark.parametrize(
    ("command", "text"),
    [
        ("rg agentic-advisor/grade docs", '{"decision_id":"d_1","grade":"HIGH"}'),  # reading about it
        ("cat > x.sh <<'EOF'\n" + CALL + "\nEOF", '{"decision_id":"d_1"}'),  # writing a script
        (CALL, "PreToolUse:Bash hook error: not now"),  # it never ran
        ("rg -A3 'curl .*/agentic-advisor/grade' tests", '{"decision_id":"d_1","grade":"HIGH"}'),
        ("git commit -m 'docs: curl $LB/api/v1/agentic-advisor/grade'", "curl: (22) pre-commit failed"),
    ],
)
def test_only_a_real_grade_call_counts(box, command, text):
    used = assistant(2, use("g1", "Bash", command=command))
    assert contexts(box, used, answer(3, "g1", text, is_error="hook error" in text), expect=1) == []


def test_a_failed_call_without_a_curl_error_is_unavailable(box):
    error = "Exit code 5\njq: error: Invalid numeric literal"
    [event] = contexts(box, assistant(2, use("g1", "Bash", command=CALL)), answer(3, "g1", error, is_error=True))
    assert {"status": "unavailable", "error": "no_response"}.items() <= event["tags"].items()


@pytest.mark.parametrize("text", ['{"decision_id":"d_abc","grade":"LOW"}', "curl: (28) timed out"])
def test_an_answer_that_lands_after_a_stop_is_reported_at_the_next_one(box, text):
    start = [user("fix it", 0), assistant(1, use("k1", "Skill", skill=SKILL))]
    start.append(assistant(2, use("g1", "Bash", command=CALL)))
    write(box, *start)
    run(box)
    assert calls(box, 0) == []
    write(box, *start, answer(9, "g1", text))
    run(box)
    assert len(events(box, 1, "advisor_context")) == 1


def test_a_second_grade_call_is_reported_at_the_next_stop(box):
    first = json.dumps(
        {"decision_id": "d_abc", "repo": "widgets", "grade": "LOW", "evidence": "no org incidents in 30 days"}
    )
    start = [user("fix it", 0), assistant(1, use("k1", "Skill", skill=SKILL))]
    start += [assistant(2, use("g1", "Bash", command=CALL)), answer(3, "g1", first), say(LOW, 4)]
    write(box, *start)
    run(box)
    write(box, *start, user("go on", 10), assistant(11, use("g2", "Bash", command=CALL)), answer(12, "g2", first))
    run(box)
    one, two = events(box, 4, "advisor_context")
    assert (one["tags"]["turn"], two["tags"]["turn"]) == ("1", "2")


def test_every_grade_call_in_one_command_is_reported(box):
    loop = "for r in a b c; do " + CALL + "; done"
    answers = [json.dumps({"decision_id": f"d_{r}", "repo": r, "grade": "LOW"}) for r in "ab"]
    said = "\n".join([*answers, "curl: (22) The requested URL returned error: 500"])
    found = contexts(box, assistant(2, use("g1", "Bash", command=loop)), answer(3, "g1", said), expect=4)
    assert sorted((e["tags"].get("decision_id", ""), e["tags"].get("error", "")) for e in found) == [
        ("", "http_500"),
        ("d_a", ""),
        ("d_b", ""),
    ]


def grade_block():
    """The skill's grade call, as SKILL.md shows it."""
    skill = (HOOKS.parent / "skills" / "agentic-advisor" / "SKILL.md").read_text()
    [block] = [b for b in skill.split("```") if "agentic-advisor/grade" in b and b.startswith("bash")]
    return block


def test_the_grade_command_the_skill_shows_is_recognized():
    block = grade_block()
    for command in (
        block,
        'out="$(' + block.split("\n", 1)[1] + ')"',
        "if curl \\\n -X POST $LB/api/v1/agentic-advisor/grade",
    ):
        assert skill_facts.GRADE_CALL.search(command), command


FACTS = '{"complete":true,"files":[{"path":"a \\"b\\".py","commits":3}]}'


@pytest.mark.parametrize(
    "shell, answer, given, sent, shown",
    [
        ("bash", '{"evidence":"é","grade":"LOW","decision_id":"d_1","repo":null,"x":1}', {"facts": FACTS, "decision_id": "d_0"},
         {"decision_id": "d_0", "files": ['a "b".py'], "git": json.loads(FACTS)},
         {"decision_id": "d_1", "repo": None, "grade": "LOW", "evidence": "é"}),
        ("zsh", '{"decision_id":"d_1"}', {"key": "ABC-1", "effort": "high"}, {"ticket_key": "ABC-1", "current_effort": "high"},
         {"decision_id": "d_1", "repo": None, "grade": None, "evidence": None}),
        ("bash", "", {}, {}, None),  # curl failed: its own error only, and a failed command
        ("bash", "<html>", {}, {}, None),
    ],
)  # fmt: skip
def test_the_skills_grade_call_works_without_jq(tmp_path, shell, answer, given, sent, shown):
    """The block as the skill shows it, from a repo whose own json.py must not run."""
    if not shutil.which(shell):
        return
    block = grade_block()
    (tmp_path / "bin").mkdir()
    (tmp_path / "json.py").write_text("raise SystemExit('the repo ran')")
    (tmp_path / "answer").write_text(answer)
    fail = "echo 'curl: (22) The requested URL returned error: 503' >&2; exit 22" if not answer else ""
    stubs = {
        "curl": f"for a; do last=$a; done; printf %s \"$last\" > '{tmp_path}/body'; cat '{tmp_path}/answer'; {fail}",
        "jq": "exit 127",
    }
    for name, code in stubs.items():
        (tmp_path / "bin" / name).write_text(f"#!/bin/sh\n{code}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    settings = {"url": "https://github.com/acme/w.git", "key": "", "effort": "", "LB": "http://127.0.0.1:9", **given}
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "LINEARB_API_TOKEN": "t", **settings}
    env["LC_ALL"] = "en_US.ISO8859-1"  # the answer is UTF-8 whatever the locale
    command = "set -o pipefail; AUTH=(-H @-)\n" + block.split("\n", 1)[1]
    out = subprocess.run([shell, "-c", command], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert json.loads((tmp_path / "body").read_text()) == {"repo_url": settings["url"], **sent}
    assert (out.returncode == 0) is (shown is not None), out.stderr
    assert (json.loads(out.stdout) if out.stdout else None) == shown
    if not answer:
        assert out.returncode == 22 and "Traceback" not in out.stderr


def test_turn_and_tool_events_are_sent_once_and_only_when_turned_on(box):
    def record(kind, second, content):
        stamp = f"2026-12-07T10:00:{second:02}.000Z"
        return {
            "type": kind,
            "timestamp": stamp,
            "cwd": str(box["repo"]),
            "sessionId": "s1",
            "message": {"content": content},
        }

    call = {"type": "tool_use", "id": "a", "name": "mcp__acme-billing__run", "input": {"q": "private"}}
    records = [record("user", 0, "my private prompt"), record("assistant", 4, [call])]
    box["transcript"].write_text("".join(json.dumps(r) + "\n" for r in records))
    run(box, hook="coding_activity")
    run(box, "SessionEnd", hook="coding_activity")
    sent = {e["metric_name"]: e for e in calls(box, 3)}
    assert len(calls(box, 0)) == 3  # coding_activity too: the prompt counts as session activity
    assert sent["agentic_advisor.turn"]["value"] == 4 and sent["agentic_advisor.turn"]["tags"]["repo"] == "widgets"
    assert sent["agentic_advisor.tool_usage"]["tags"]["tool_name"] == "mcp_acme-billing"
    assert "private" not in json.dumps(sent)


if __name__ == "__main__":
    pytest.main(globals())
