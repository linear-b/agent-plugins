"""Cases for the health events: install, heartbeat and queued errors, end to end with a stubbed curl. Run with python3."""

import json
import os
import subprocess
import sys
import time

import mini_pytest as pytest  # first: it puts the hooks on sys.path
import events
import health
import hooklib
import org_settings

HOOKS = pytest.HOOKS
HOUR_MS = 3600 * 1000
CURL = """#!/usr/bin/env bash
while [ $# -gt 0 ]; do
  case "$1" in --data-binary) t="$(mktemp "$STUB_DIR/tmp.XXXXXX")"; cat "${2#@}" > "$t"; mv "$t" "$STUB_DIR/call.${t##*.}"; shift ;; esac
  shift
done
cat >/dev/null
printf '%s\\n%s' "${STUB_BODY:-}" "${STUB_CODE:-200}"
"""


@pytest.fixture
def box(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    curl = tmp_path / "bin" / "curl"
    curl.write_text(CURL)
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setenv("STUB_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("LINEARB_API_TOKEN", "test-token")
    return tmp_path


def folder():
    return hooklib.state_dir()


def kinds(found):
    return [(t["kind"], t.get("stage"), t.get("reason"), value) for t, value in found]


def sent(box, expect):
    for _ in range(25 if expect else 3):  # curl runs detached
        if len(list(box.glob("call.*"))) >= max(expect, 1):
            break
        time.sleep(0.2)
    return [json.loads(p.read_text()) for p in sorted(box.glob("call.*"))]


def test_first_report_sends_install_and_heartbeat_then_nothing_that_day(box):
    now = int(time.time() * 1000)
    assert kinds(health.due(now, "2026-12-22", folder())) == [("install", None, None, 1), ("heartbeat", None, None, 1)]
    assert health.due(now + 1000, "2026-12-22", folder()) == []


def test_a_new_day_sends_a_heartbeat_and_a_new_version_an_install(box, monkeypatch):
    now = int(time.time() * 1000)
    health.due(now, "2026-12-22", folder())
    assert kinds(health.due(now, "2026-12-23", folder())) == [("heartbeat", None, None, 1)]
    monkeypatch.setattr(health, "version", lambda: "9.9.9")
    found = health.due(now, "2026-12-23", folder())
    assert kinds(found) == [("install", None, None, 1)] and found[0][0]["from_version"] == hooklib.version()


def test_two_versions_side_by_side_announce_themselves_once(box, monkeypatch):
    now = int(time.time() * 1000)
    health.due(now, "2026-12-22", folder())
    monkeypatch.setattr(health, "version", lambda: "9.9.9")
    assert kinds(health.due(now, "2026-12-22", folder())) == [("install", None, None, 1)]
    for v in (hooklib.version(), "9.9.9", hooklib.version()):  # an old session and a new one, turn by turn
        monkeypatch.setattr(health, "version", lambda v=v: v)
        assert health.due(now, "2026-12-22", folder()) == []


def test_an_error_goes_out_at_once_then_at_most_hourly_with_its_count(box):
    now = int(time.time() * 1000)
    health.due(now, "2026-12-22", folder())
    for _ in range(3):
        hooklib.note("settings", "http_500")
    hooklib.note("otlp", "curl_28")
    assert kinds(health.due(now, "2026-12-22", folder())) == [
        ("error", "settings", "http_500", 3),
        ("error", "otlp", "curl_28", 1),
    ]
    hooklib.note("settings", "http_500")
    hooklib.note("settings", "http_500")
    assert health.due(now + HOUR_MS // 2, "2026-12-22", folder()) == []  # counted, not sent
    hooklib.note("settings", "http_500")
    assert kinds(health.due(now + HOUR_MS, "2026-12-22", folder())) == [("error", "settings", "http_500", 3)]


def test_note_keeps_codes_only_and_stops_with_telemetry_off(box, monkeypatch):
    now = int(time.time() * 1000)
    health.due(now, "2026-12-22", folder())
    hooklib.note("send", "http 500 /home/dev/secret\nnext")
    assert kinds(health.due(now, "2026-12-22", folder())) == [("error", "send", "http_500__home_dev_secret_next", 1)]
    monkeypatch.setenv("LINEARB_TELEMETRY", "0")
    hooklib.note("send", "http_500")
    monkeypatch.setenv("LINEARB_TELEMETRY", "1")
    assert health.due(now + HOUR_MS, "2026-12-22", folder()) == []


def test_a_planted_link_is_never_followed(box, tmp_path):
    os.makedirs(folder(), exist_ok=True)
    target = tmp_path / "elsewhere"
    target.write_text("")
    os.symlink(target, os.path.join(folder(), f"health.{hooklib.SOURCE}.errors"))
    hooklib.note("send", "http_500")
    assert health.due(int(time.time() * 1000), "2026-12-22", folder()) == [] and target.read_text() == ""


def test_an_unsaved_state_sends_nothing_and_keeps_the_queue(box, monkeypatch):
    now = int(time.time() * 1000)
    hooklib.note("grade", "http_500")
    save = health._save
    monkeypatch.setattr(health, "_save", lambda path, state: False)
    assert health.due(now, "2026-12-22", folder()) == []
    monkeypatch.setattr(health, "_save", save)
    assert kinds(health.due(now, "2026-12-22", folder())) == [
        ("install", None, None, 1),
        ("heartbeat", None, None, 1),
        ("error", "grade", "http_500", 1),
    ]


def test_a_failed_save_leaves_no_temp_file(box, monkeypatch):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    os.makedirs(folder(), exist_ok=True)
    before = set(os.listdir(folder()))
    monkeypatch.setattr(health.json, "dump", full)
    assert health._save(os.path.join(folder(), f"health.{hooklib.SOURCE}.json"), {}) is False
    assert set(os.listdir(folder())) - before <= {"report.log"}


def test_a_requeue_that_cannot_open_its_queue_is_logged(box, monkeypatch):
    gone = str(box / "gone")  # a folder that isn't there: the queue can't be opened
    said = []
    monkeypatch.setattr(health, "_paths", lambda folder: (f"{gone}/q", f"{gone}/s"))
    monkeypatch.setattr(health, "log", said.append)
    health.requeue({"metric_name": events.Metric.HEALTH, "tags": {"kind": "heartbeat"}})
    assert said == ["health: error: could not requeue a health event"]


def test_a_crash_in_a_hook_is_queued_by_type_and_place(box):
    def broken():
        raise KeyError("x")

    hooklib.run(broken)
    found = health.due(int(time.time() * 1000), "2026-12-22", folder())
    assert [t["reason"] for t, _ in found if t["kind"] == "error"] == [f"KeyError@health_cases.py:{broken.__code__.co_firstlineno + 1}"]


def test_failed_sends_and_settings_fetches_are_queued(box, monkeypatch):
    monkeypatch.setenv("STUB_CODE", "401")
    events._post({"metric_name": "x"})
    monkeypatch.setenv("STUB_CODE", "503")
    monkeypatch.setattr(org_settings, "SOURCE", "claude-code")
    org_settings.refresh(wait=True, key="test-token")
    found = health.due(int(time.time() * 1000), "2026-12-22", folder())
    assert [(t["stage"], t["reason"]) for t, _ in found if t["kind"] == "error"] == [("send", "http_401"), ("settings", "http_503")]


@pytest.mark.parametrize("code, again", [("503", True), ("000", True), ("429", True), ("401", False), ("301", False), ("200", False)])
def test_a_health_send_that_may_still_succeed_is_due_again(box, monkeypatch, code, again):
    now = int(time.time() * 1000)
    hooklib.note("grade", "http_500")
    found = health.due(now, "2026-12-22", folder())
    monkeypatch.setenv("STUB_CODE", code)
    events._post_all([("h", events.event(events.Metric.HEALTH, v, now, "", ("", "none"), "", t)) for t, v in found], "Stop")
    hooklib.note("grade", "http_500")
    want = [("install", None, None, 1), ("heartbeat", None, None, 1), ("error", "grade", "http_500", 2)] if again else []
    if int(code) >= 400:  # the refused sends are failures too, one per event
        want.append(("error", "send", f"http_{code}", 3))
    assert sorted(kinds(health.due(now + 1000, "2026-12-22", folder())), key=str) == sorted(want, key=str)


def test_otlp_outcomes_become_codes():
    sys.path.insert(0, str(HOOKS.parent / "adapters/kiro"))
    import otlp

    assert otlp._reason("HTTP 404") == "http_404"
    assert otlp._reason("curl exit 28 (curl: (28) Operation timed out)") == "curl_28"
    assert otlp._reason("error: TimeoutExpired") == "TimeoutExpired"


def run_hook(box, event, *args, env=None):
    payload = json.dumps({"hook_event_name": event, "cwd": str(box)})
    environ = {**os.environ, "AGENTIC_ADVISOR_POST_WAIT": "1", **(env or {})}
    subprocess.run([sys.executable, "-EsB", str(HOOKS / "health.py"), *args], input=payload, text=True, env=environ, check=True)


def test_the_stop_hook_posts_health_events_with_the_settings_in_use(box):
    hooklib.note("grade", "http_403")
    run_hook(box, "Stop", env={"LINEARB_AGENTIC_ADVISOR_MODES": "observability"})
    posted = sent(box, 3)
    assert {p["metric_name"] for p in posted} == {"agentic_advisor.health"}
    assert sorted(p["tags"]["kind"] for p in posted) == ["error", "heartbeat", "install"]
    error = next(p for p in posted if p["tags"]["kind"] == "error")
    assert (error["tags"]["stage"], error["tags"]["reason"], error["value"]) == ("grade", "http_403", 1)
    assert all(p["tags"]["observability"] == "on" and p["tags"]["org_settings"] == "none" for p in posted)
    assert len({p["timestamp"] for p in posted}) == 3  # one row per metric and time


def test_org_settings_count_as_saved_when_either_is(box, monkeypatch):
    monkeypatch.setattr(org_settings, "saved", lambda name: True if name == "effort_optimization" else None)
    assert health.settings()["org_settings"] == "saved"
    monkeypatch.setattr(org_settings, "saved", lambda name: None)
    assert health.settings()["org_settings"] == "none"


def test_only_turn_ends_or_an_install_send(box):
    run_hook(box, "UserPromptSubmit")
    assert sent(box, 0) == []
    run_hook(box, "", "--install")
    assert sorted(p["tags"]["kind"] for p in sent(box, 2)) == ["heartbeat", "install"]


def test_nothing_without_a_token_or_with_telemetry_off(box):
    run_hook(box, "Stop", env={"LINEARB_API_TOKEN": ""})
    run_hook(box, "Stop", env={"LINEARB_TELEMETRY": "off"})
    assert sent(box, 0) == []


if __name__ == "__main__":
    pytest.main(globals())
