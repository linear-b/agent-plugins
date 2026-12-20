"""Cases for the org settings: which value wins, the saved copy and its refresh. Run directly with python3."""

import json
import os
import re
import subprocess
import time

import mini_pytest as pytest  # first: it puts the hooks on sys.path
import org_settings
from mini_pytest import HOOKS

PLUGIN = HOOKS.parent
CURL = """#!/usr/bin/env bash
echo "$*" >> "$STUB_DIR/argv"
cat >> "$STUB_DIR/stdin"
sleep "${STUB_SLEEP:-0}"
printf '%s\\n%s' "${STUB_BODY:-}" "${STUB_CODE:-200}"
"""


@pytest.fixture
def stub(tmp_path, monkeypatch):
    """A curl that answers what STUB_BODY and STUB_CODE say, and a token."""
    (tmp_path / "bin").mkdir()
    curl = tmp_path / "bin" / "curl"
    curl.write_text(CURL)
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setenv("STUB_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("LINEARB_API_TOKEN", "lb_agentic_test")
    monkeypatch.setattr(org_settings, "SOURCE", "claude-code")
    return tmp_path


def answer(monkeypatch, body, code="200"):
    monkeypatch.setenv("STUB_BODY", body if isinstance(body, str) else json.dumps(body))
    monkeypatch.setenv("STUB_CODE", code)


def calls(stub):
    path = stub / "argv"
    lines = path.read_text().splitlines() if path.exists() else []
    return [line for line in lines if "/agentic-advisor/settings" in line]  # -w's newline splits each call


def org(stub):
    return stub / "cache" / "agentic-advisor" / "org"


def age(stub):
    return time.time() - os.stat(org(stub) / "checked").st_mtime


@pytest.mark.parametrize(
    "modes, enabled, want",
    [("", "", False), ("observability", "", True), ("effort, ALL", "", True), ("observability", "false", False)],
)
def test_telemetry_without_an_org_choice_follows_the_variables(stub, monkeypatch, modes, enabled, want):
    monkeypatch.setenv("LINEARB_AGENTIC_ADVISOR_MODES", modes)
    monkeypatch.setenv("LINEARB_AGENTIC_ADVISOR_ENABLED", enabled)
    assert org_settings.observability() is want


def test_kiro_saved_mode_counts_only_when_passed():
    assert org_settings.observability("observability") is True
    assert org_settings.observability("") is False


@pytest.mark.parametrize("enabled, want", [("", True), ("1", True), ("false", False), ("OFF", False)])
def test_effort_optimization_without_an_org_choice_follows_the_switch(stub, monkeypatch, enabled, want):
    monkeypatch.setenv("LINEARB_AGENTIC_ADVISOR_ENABLED", enabled)
    assert org_settings.effort_optimization() is want


def test_the_org_choice_beats_the_machine_variables(stub, monkeypatch):
    answer(monkeypatch, {"observability": False, "effort_optimization": True})
    org_settings.refresh(wait=True)
    monkeypatch.setenv("LINEARB_AGENTIC_ADVISOR_MODES", "all")
    monkeypatch.setenv("LINEARB_AGENTIC_ADVISOR_ENABLED", "false")
    assert org_settings.observability() is False and org_settings.observability("observability") is False
    assert org_settings.effort_optimization() is True


def test_refresh_saves_one_file_per_setting_and_sends_the_token_on_stdin(stub, monkeypatch):
    answer(monkeypatch, {"observability": True, "effort_optimization": False})
    org_settings.refresh(wait=True)
    assert (org(stub) / "observability").read_text() == "on\n"
    assert (org(stub) / "effort-optimization").read_text() == "off\n"
    assert oct(os.stat(org(stub)).st_mode & 0o777) == "0o700"
    (call,) = calls(stub)
    assert call.endswith("http://127.0.0.1:9/api/v1/agentic-advisor/settings") and "lb_agentic" not in call
    assert (stub / "stdin").read_text() == "x-api-key: lb_agentic_test\n"


def test_null_means_not_chosen_and_a_bad_value_keeps_the_copy(stub, monkeypatch):
    answer(monkeypatch, {"observability": True, "effort_optimization": False})
    org_settings.refresh(wait=True)
    os.utime(org(stub) / "checked", (0, 0))
    answer(monkeypatch, {"observability": None, "effort_optimization": "yes"})
    org_settings.refresh(wait=True)
    assert org_settings.saved("observability") is None
    assert org_settings.saved("effort_optimization") is False


def test_a_fresh_copy_is_not_fetched_again_until_3_hours(stub, monkeypatch):
    answer(monkeypatch, {"observability": True, "effort_optimization": True})
    org_settings.refresh(wait=True)
    org_settings.refresh(wait=True)
    assert len(calls(stub)) == 1
    old = time.time() - org_settings.MAX_AGE_S - 1
    os.utime(org(stub) / "checked", (old, old))
    org_settings.refresh(wait=True)
    assert len(calls(stub)) == 2


@pytest.mark.parametrize(
    "body, code, retry_s",
    [("boom", "500", org_settings.RETRY_S), ("", "000", org_settings.RETRY_S), ("[]", "200", org_settings.RETRY_S),
     ("not json", "200", org_settings.RETRY_S), ("{}", "403", org_settings.MAX_AGE_S), ("{}", "404", org_settings.MAX_AGE_S)],
)
def test_a_failed_refresh_keeps_the_last_copy(stub, monkeypatch, body, code, retry_s):
    answer(monkeypatch, {"observability": True, "effort_optimization": False})
    org_settings.refresh(wait=True)
    os.utime(org(stub) / "checked", (0, 0))
    answer(monkeypatch, body, code)
    org_settings.refresh(wait=True)
    assert org_settings.saved("observability") is True and org_settings.saved("effort_optimization") is False
    # tried again once retry_s has passed, not on every hook
    assert abs(age(stub) - (org_settings.MAX_AGE_S - retry_s)) < 5


def test_a_failure_with_no_copy_keeps_todays_behavior(stub, monkeypatch):
    answer(monkeypatch, "", "503")
    org_settings.refresh(wait=True)
    assert org_settings.saved("observability") is None and org_settings.effort_optimization() is True


def test_no_token_no_call(stub, monkeypatch):
    monkeypatch.setenv("LINEARB_API_TOKEN", "")
    org_settings.refresh(wait=True)
    assert calls(stub) == []


def test_a_hung_server_is_given_up_on_within_the_limit(stub, monkeypatch):
    answer(monkeypatch, {"observability": True})
    monkeypatch.setenv("STUB_SLEEP", "20")
    start = time.time()
    org_settings.refresh(wait=True)
    assert time.time() - start < org_settings.TIMEOUT_S + 2
    assert org_settings.saved("observability") is None


def test_claude_code_refreshes_in_the_background(stub, monkeypatch):
    answer(monkeypatch, {"observability": True, "effort_optimization": False})
    monkeypatch.setenv("STUB_SLEEP", "1")
    start = time.time()
    org_settings.refresh()
    assert time.time() - start < 0.5  # the hook doesn't wait
    for _ in range(40):
        if org_settings.saved("effort_optimization") is False:
            break
        time.sleep(0.1)
    assert org_settings.saved("effort_optimization") is False and org_settings.saved("observability") is True


def test_kiro_never_refreshes_in_the_background(stub, monkeypatch):
    monkeypatch.setattr(org_settings, "SOURCE", "kiro")
    org_settings.refresh()
    time.sleep(0.3)
    assert calls(stub) == [] and not (org(stub) / "checked").exists()


def test_another_token_or_server_ignores_the_copy_and_fetches_its_own(stub, monkeypatch):
    answer(monkeypatch, {"observability": True, "effort_optimization": False})
    org_settings.refresh(wait=True)
    monkeypatch.setenv("LINEARB_API_TOKEN", "lb_agentic_other")
    assert org_settings.saved("observability") is None and org_settings.effort_optimization() is True
    org_settings.refresh(wait=True)
    # the old org's files are gone at once (the skill reads them without the scope), and this org's are due soon
    assert not any((org(stub) / f).exists() for f in ("observability", "effort-optimization", "scope"))
    assert len(calls(stub)) == 1 and abs(age(stub) - (org_settings.MAX_AGE_S - org_settings.RETRY_S)) < 5
    old = time.time() - org_settings.MAX_AGE_S - 1
    os.utime(org(stub) / "checked", (old, old))
    answer(monkeypatch, {"observability": None, "effort_optimization": True})
    org_settings.refresh(wait=True)
    assert len(calls(stub)) == 2 and org_settings.saved("effort_optimization") is True
    monkeypatch.setenv("LINEARB_API_URL", "http://127.0.0.1:8")
    assert org_settings.saved("effort_optimization") is None


def test_two_orgs_in_turn_dont_refetch_on_every_hook(stub, monkeypatch):
    answer(monkeypatch, {"observability": True, "effort_optimization": True})
    org_settings.refresh(wait=True)
    for token in ("lb_agentic_b", "lb_agentic_test", "lb_agentic_b", "lb_agentic_test"):
        monkeypatch.setenv("LINEARB_API_TOKEN", token)
        org_settings.refresh(wait=True)
    assert len(calls(stub)) == 1


def test_a_fetch_that_dies_is_tried_again_within_the_retry_window(stub, monkeypatch):
    monkeypatch.setattr(org_settings, "_fetch", lambda key, mark: None)  # killed before it stamps
    org_settings.refresh(wait=True)
    assert abs(age(stub) - (org_settings.MAX_AGE_S - org_settings.RETRY_S)) < 5


def logged(stub):
    path = stub / "cache" / "agentic-advisor" / "report.log"
    return path.read_text() if path.exists() else ""


def save(stub, **values):
    org(stub).mkdir(parents=True, exist_ok=True)
    for name, value in values.items():
        (org(stub) / org_settings.FILES[name]).write_text(value + "\n")
    (org(stub) / "scope").write_text(org_settings._scope(org_settings._key()) + "\n")


@pytest.mark.parametrize("saved, modes, reached", [("off", "all", False), ("on", "", True)])
def test_coding_activity_follows_the_org_telemetry(stub, monkeypatch, saved, modes, reached):
    monkeypatch.setenv("LINEARB_AGENTIC_ADVISOR_MODES", modes)
    save(stub, observability=saved)
    hook("coding_activity", "Stop", dict(os.environ))
    assert ("activity: skip: no readable transcript" in logged(stub)) is reached  # past the gate, then no transcript


@pytest.mark.parametrize("saved, enabled, skipped", [("off", "", True), ("on", "false", False)])
def test_the_report_follows_the_org_effort_optimization(stub, monkeypatch, saved, enabled, skipped):
    monkeypatch.setenv("LINEARB_AGENTIC_ADVISOR_ENABLED", enabled)
    save(stub, effort_optimization=saved)
    hook("report", "Stop", dict(os.environ))
    assert ("skip: effort optimization is off" in logged(stub)) is skipped
    assert ("no readable transcript" in logged(stub)) is not skipped


def hook(name, event, env, prompt="fix LINBEE-1 please"):
    data = json.dumps({"hook_event_name": event, "session_id": "s1", "cwd": "/", "prompt": prompt})
    out = subprocess.run([str(HOOKS / "run.sh"), name], input=data, capture_output=True, text=True, env=env)
    return out.stdout


@pytest.mark.parametrize("saved, enabled, nudged", [("off", "", False), ("on", "false", True), (None, "false", False)])
def test_the_trigger_follows_the_org_effort_optimization(stub, monkeypatch, saved, enabled, nudged):
    monkeypatch.setenv("LINEARB_API_TOKEN", "")  # no refresh: the saved copy alone decides
    monkeypatch.setenv("LINEARB_AGENTIC_ADVISOR_ENABLED", enabled)
    if saved:
        org(stub).mkdir(parents=True)
        (org(stub) / "effort-optimization").write_text(saved + "\n")
    assert ("agentic-advisor" in hook("trigger", "UserPromptSubmit", dict(os.environ))) is nudged


def test_kiro_refreshes_inside_its_report_hook(stub, monkeypatch):
    answer(monkeypatch, {"observability": True, "effort_optimization": True})
    monkeypatch.setenv("HOME", str(stub))
    data = json.dumps({"hook_event_name": "Stop", "session_id": "sess_x", "cwd": str(stub)})
    subprocess.run([str(PLUGIN / "kiro" / "kiro-hook.sh"), "report"], input=data, capture_output=True, text=True)
    assert org_settings.saved("observability") is True
    assert len(calls(stub)) == 1


@pytest.mark.parametrize("saved, enabled, off", [("off", "", True), ("on", "false", False), ("", "no", True), ("", "", False)])
def test_the_skill_reads_the_org_choice_in_its_first_call(stub, monkeypatch, saved, enabled, off):
    """The command SKILL.md tells the agent to run, as written, and its rule."""
    text = (PLUGIN / "skills" / "agentic-advisor" / "SKILL.md").read_text()
    command = re.search(r"Your first Bash call starts with `([^`]+)`", text).group(1)
    if saved:
        org(stub).mkdir(parents=True)
        (org(stub) / "effort-optimization").write_text(saved + "\n")
    env = {**os.environ, "LINEARB_AGENTIC_ADVISOR_ENABLED": enabled, "CLAUDE_EFFORT": "high"}
    out = subprocess.run(["bash", "-c", command], capture_output=True, text=True, env=env).stdout
    assert out == f"enabled={enabled} org={saved} effort=high\n"
    is_off = out.split()[1] == "org=off" or (out.split()[1] == "org=" and enabled.lower() in ("0", "false", "off", "no"))
    assert is_off is off


if __name__ == "__main__":
    pytest.main(globals())
