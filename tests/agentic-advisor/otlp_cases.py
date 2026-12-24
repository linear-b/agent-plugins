"""The Kiro OTLP sender's unit cases: the metrics it builds, Kiro's credits, and the shared retry folder. Run with python3."""

import json
import os
import time

import mini_pytest as pytest  # first: it puts the hooks on sys.path

import sys  # noqa: E402

sys.path.insert(0, str(pytest.HOOKS.parent / "adapters/kiro"))
import otlp  # noqa: E402

KEY = "lb_agentic_0123456789abcdef"
MS = 1797505048000
SENT = {"repo": "widgets", "branch": "ABC-1-fix", "ticket": "ABC-1", "session_id": "sess_1"}
WHO = {"user.email": "dev@example.com", "repo": "widgets", "branch": "ABC-1-fix", "ticket": "ABC-1", "session.id": "sess_1"}


def payload(metric, value, **tags):
    return {
        "metric_name": f"agentic_advisor.{metric}",
        "timestamp": MS,
        "value": value,
        "entity": {"repo_url": "https://github.com/acme/widgets.git", "contributor_email": "dev@example.com"},
        "tags": {**SENT, **tags},
    }


def by_metric(found):
    return {(m, json.dumps({k: v for k, v in a.items() if k not in WHO})): n for m, n, _, a in found}


def test_coding_activity_becomes_the_readers_totals_and_zeros_are_left_out():
    p = payload("coding_activity", 5, ai_lines_added="5", ai_lines_deleted="2", edits_applied="1", edits_rejected="0",
                commits="1", prs="0", committed_lines_added="9", turns="3", files_touched="5", file_types="py:2,md:1")
    assert by_metric(otlp.points([p])) == {
        ("coding_activity.ai_lines_added", "{}"): 5,
        ("coding_activity.ai_lines_deleted", "{}"): 2,
        ("coding_activity.edits_applied", "{}"): 1,
        ("coding_activity.commits", "{}"): 1,
        ("coding_activity.files_touched", '{"file.extension": "py"}'): 2,
        ("coding_activity.files_touched", '{"file.extension": "md"}'): 1,
        ("coding_activity.files_touched", '{"file.extension": "other"}'): 2,
    }


def test_each_point_carries_who_where_and_the_session():
    (_, _, ms, attrs), *_ = otlp.points([payload("turn", 12, prompts="1")])
    assert ms == MS and attrs == WHO


def test_a_turn_counts_its_prompt_and_active_seconds():
    found = by_metric(otlp.points([payload("turn", 42, prompts="1"), payload("turn", 7, prompts="0")]))
    assert found == {("turn.count", "{}"): 1, ("turn.active_seconds", "{}"): 7}  # the later part of a turn adds time only


def test_tools_skills_and_mcp_servers_keep_their_real_names():
    found = otlp.points([
        payload("tool_usage", 3, tool_name="Read"),
        payload("tool_usage", 2, tool_name="Skill", skill_name="release-notes", typed=""),
        payload("tool_usage", 4, tool_name="mcp_acme-billing"),
    ])
    assert by_metric(found) == {
        ("tool.calls", '{"tool.name": "Read"}'): 3,
        ("tool.calls", '{"tool.name": "Skill"}'): 2,
        ("skill.uses", '{"skill.name": "release-notes"}'): 2,
        ("tool.calls", '{"tool.name": "mcp_acme-billing"}'): 4,
        ("mcp.calls", '{"mcp.server": "acme-billing"}'): 4,
    }


def test_a_typed_skill_is_a_use_but_not_the_agents_tool_call():
    found = by_metric(otlp.points([payload("tool_usage", 1, tool_name="Skill", skill_name="deploy", typed="1")]))
    assert found == {("skill.uses", '{"skill.name": "deploy"}'): 1}


def test_only_a_decision_is_a_grade():
    found = otlp.points([
        payload("effort_decision", 3, phase="decision", effort_level="HIGH"),
        payload("effort_decision", 0, phase="tokens", effort_level="HIGH"),
        payload("effort_decision", 0, label="baseline"),
        payload("skill_usage", 1, outcome="graded"),
        payload("advisor_context", 1, status="received"),
    ])
    assert by_metric(found) == {("grade.count", '{"grade": "HIGH"}'): 1}


def test_nothing_but_counts_and_names_is_sent():
    p = payload("coding_activity", 1, ai_lines_added="1", evidence="rework 3%", model="x", effort="high")
    p["tags"]["prompt"] = "secret prompt text"
    body = otlp.request(otlp.points([p]), "1.14.0")
    assert "secret" not in body and "rework" not in body and "github.com" not in body


def test_the_request_is_otlp_json_the_collector_and_reader_accept():
    found = otlp.points([payload("turn", 9, prompts="1")]) + [("credits", 0.25, MS, WHO)]
    body = json.loads(otlp.request(found, "1.14.0"))
    rm = body["resourceMetrics"][0]
    assert {"key": "service.name", "value": {"stringValue": "linearb-agentic-advisor-kiro"}} in rm["resource"]["attributes"]
    metrics = {m["name"]: m["sum"] for m in rm["scopeMetrics"][0]["metrics"]}
    assert set(metrics) == {"linearb_agentic_advisor.turn.count", "linearb_agentic_advisor.turn.active_seconds",
                            "linearb_agentic_advisor.credits"}
    credits = metrics["linearb_agentic_advisor.credits"]
    assert credits["aggregationTemporality"] == 1 and credits["isMonotonic"] is True
    point = credits["dataPoints"][0]
    assert point["asDouble"] == 0.25 and point["timeUnixNano"] == str(MS * 1_000_000)
    assert {"key": "user.email", "value": {"stringValue": "dev@example.com"}} in point["attributes"]


def test_empty_attributes_are_left_out():
    body = json.loads(otlp.request([("turn.count", 1, MS, {**WHO, "ticket": "", "branch": ""})], ""))
    point = body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]["sum"]["dataPoints"][0]
    assert [a["key"] for a in point["attributes"]] == ["user.email", "repo", "session.id"]


@pytest.mark.parametrize("key, modes, off, expected", [
    (KEY, "observability", "", True),
    (KEY, "grading, all", "", True),
    (KEY, "", "", False),
    ("lb_otel_0123", "observability", "", False),
    ("a-general-api-token", "observability", "", False),
    (KEY, "observability", "LINEARB_TELEMETRY", False),
    (KEY, "observability", "LINEARB_AGENTIC_ADVISOR_ENABLED", False),
])
def test_only_coding_telemetry_with_an_agentic_key_goes_to_otel(monkeypatch, key, modes, off, expected):
    if off:
        monkeypatch.setenv(off, "0")
    assert otlp.wanted(key, modes) is expected



@pytest.mark.parametrize("saved, modes, expected", [("off", "all", False), ("on", "", True)])
def test_the_org_telemetry_setting_beats_the_mode(monkeypatch, tmp_path, saved, modes, expected):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    org = tmp_path / "agentic-advisor" / "org"
    org.mkdir(parents=True)
    (org / "observability").write_text(saved + "\n")
    assert otlp.wanted(KEY, modes) is expected

def summary(rid, usage, at=None, unit="credit"):
    at = at or time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    turn = {"unit": unit, "unitPlural": unit + "s", "usage": usage, "usedTools": ["read_file"]}
    return json.dumps({"id": rid, "timestamp": at, "payload": {"type": "usage_summary", "promptTurnSummaries": [turn],
                                                                "status": "success"}}) + "\n"


def test_credits_are_read_once_from_kiros_turn_summaries(tmp_path):
    source, state = tmp_path / "messages.jsonl", {}
    source.write_text('{"id":"a","payload":{"type":"user","content":"usage_summary in a prompt"}}\n' + summary("s1", 0.5))
    assert [n for n, _ in otlp.new_credits(str(source), state)] == [0.5]
    with open(source, "a") as f:
        f.write(summary("s2", 1.25) + summary("s3", 0.2, unit="token") + '{"id":"s4","payload":{"type":"usage')
    assert [n for n, _ in otlp.new_credits(str(source), state)] == [1.25]  # the half-written line waits
    assert otlp.new_credits(str(source), state) == []


def test_a_file_kiro_rewrote_shorter_never_counts_a_turn_twice(tmp_path):
    source, state = tmp_path / "messages.jsonl", {}
    source.write_text('{"id":"x","payload":{"type":"user","content":"' + "x" * 500 + '"}}\n' + summary("s1", 0.5))
    otlp.new_credits(str(source), state)
    source.write_text(summary("s1", 0.5) + summary("s2", 0.75))
    assert [n for n, _ in otlp.new_credits(str(source), state)] == [0.75]


def test_a_file_rewritten_then_grown_past_the_old_offset_loses_no_credits(tmp_path):
    source, state = tmp_path / "messages.jsonl", {}
    source.write_text('{"id":"x","payload":{"type":"user","content":"' + "x" * 500 + '"}}\n' + summary("s1", 0.5))
    otlp.new_credits(str(source), state)
    source.write_text(summary("s1", 0.5) + summary("s2", 0.25) + summary("s3", 0.125) + summary("s4", 0.0625))
    assert [n for n, _ in otlp.new_credits(str(source), state)] == [0.25, 0.125, 0.0625]


def test_an_earlier_days_credits_are_not_sent(tmp_path):
    source = tmp_path / "messages.jsonl"
    source.write_text(summary("old", 3.0, at="2020-01-01T10:00:00.000Z") + summary("new", 0.5))
    assert [n for n, _ in otlp.new_credits(str(source), {})] == [0.5]


def test_a_turn_that_ends_before_utc_midnight_is_still_counted_after_it(tmp_path):
    source, state = tmp_path / "messages.jsonl", {}
    source.write_text("")
    otlp.new_credits(str(source), state)  # the session's first report, yesterday
    state["since_ms"] -= 86_400_000
    late = time.strftime("%Y-%m-%dT23:59:58.000Z", time.gmtime(state["since_ms"] / 1000))
    source.write_text(summary("s1", 0.5, at=late))
    assert [n for n, _ in otlp.new_credits(str(source), state)] == [0.5]


def test_no_session_file_means_no_credits():
    assert otlp.new_credits("", {}) == []


# A stub curl: what it was sent goes to calls/, its answer comes from code (curl's exit 7 when it says "down").
STUB = """#!/usr/bin/env bash
head -c 200 > "{box}/key.$$"
code="$(cat "{box}/code" 2>/dev/null || echo 202)"
n="$(ls "{box}/calls" | wc -l | tr -d ' ')"
for a in "$@"; do case "$a" in @-) ;; @*) cp "${{a#@}}" "{box}/calls/$(printf %04d "$n")" ;; esac; done
[ "$code" = down ] && {{ echo "curl: (7) Failed to connect" >&2; exit 7; }}
printf '%s' "$code"
"""


@pytest.fixture
def box(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    (tmp_path / "calls").mkdir()
    (tmp_path / "spool").mkdir()
    (tmp_path / "bin" / "curl").write_text(STUB.format(box=tmp_path))
    os.chmod(tmp_path / "bin" / "curl", 0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}/bin:{os.environ['PATH']}")
    return tmp_path


def sent(box):
    return [p.read_text() for p in sorted((box / "calls").iterdir())]


def saved(box):
    return sorted(p.name for p in (box / "spool").iterdir())


def counts(found=None):
    return found or [("turn.count", 1, MS, WHO)]


def test_a_sent_request_is_not_kept_and_the_key_is_a_header_only(box):
    otlp.flush(counts(), KEY, str(box / "spool"), "1.14.0")
    assert len(sent(box)) == 1 and saved(box) == []
    assert KEY not in sent(box)[0]
    assert [p.read_text() for p in box.glob("key.*")] == [f"x-auth-key: {KEY}\n"]


@pytest.mark.parametrize("code", ["down", "503", "429"])
def test_a_failed_request_is_kept_without_the_key_and_resent_unchanged(box, code):
    (box / "code").write_text(code)
    otlp.flush(counts(), KEY, str(box / "spool"))
    [name] = saved(box)
    kept = (box / "spool" / name).read_text()
    assert name.startswith(time.strftime("%Y-%m-%d.", time.gmtime())) and KEY not in kept
    (box / "code").write_text("202")
    otlp.flush([], KEY, str(box / "spool"))  # the next turn, with nothing new of its own
    assert saved(box) == [] and sent(box)[-1] == kept


def test_a_refused_request_is_dropped_not_retried(box):
    (box / "code").write_text("401")
    otlp.flush(counts(), KEY, str(box / "spool"))
    assert saved(box) == []


def test_while_the_collector_is_down_one_try_per_report(box):
    (box / "spool" / f"{time.strftime('%Y-%m-%d', time.gmtime())}.1.a.json").write_text("{}")
    (box / "code").write_text("down")
    otlp.flush(counts(), KEY, str(box / "spool"))
    assert len(sent(box)) == 1 and len(saved(box)) == 2


def test_an_earlier_days_request_is_dropped_unsent(box):
    (box / "spool" / "2020-01-01.1.a.json").write_text("{}")
    (box / "spool" / "x.state").write_text("{}")
    otlp.flush([], KEY, str(box / "spool"))
    assert sent(box) == [] and saved(box) == ["x.state"]


def test_saved_requests_go_oldest_first_and_a_report_sends_a_few(box):
    today = time.strftime("%Y-%m-%d", time.gmtime())
    for n in range(6):
        (box / "spool" / f"{today}.{n}.a.json").write_text(json.dumps({"n": n}))
    otlp.flush(counts(), KEY, str(box / "spool"))
    assert [json.loads(b) for b in sent(box)] == [{"n": n} for n in range(otlp.MAX_SENDS)]
    assert len(saved(box)) == 7 - otlp.MAX_SENDS


def test_a_slow_collector_is_cut_off_within_the_budget(box, monkeypatch):
    (box / "bin" / "curl").write_text("#!/usr/bin/env bash\ncat >/dev/null\nexec sleep 30\n")
    monkeypatch.setattr(otlp, "BUDGET_S", 2)
    start = time.monotonic()
    otlp.flush(counts(), KEY, str(box / "spool"))
    assert time.monotonic() - start < 6 and len(saved(box)) == 1


if __name__ == "__main__":
    pytest.main(globals())
