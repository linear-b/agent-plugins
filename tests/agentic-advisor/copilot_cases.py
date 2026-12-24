"""Cases for the GitHub Copilot adapter, run the way adapters/copilot/hooks.json starts it, with a stubbed curl. Run with python3."""

import fcntl
import json
import os
import pathlib
import signal
import stat
import subprocess
import sys
import time

import mini_pytest as pytest  # first: it puts the hooks on sys.path

PLUGIN = pytest.HOOKS.parent
sys.path[:0] = [str(PLUGIN / "adapters/copilot"), str(PLUGIN / "adapters/common")]
import copilot_transcript as ct  # noqa: E402
import hooklib  # noqa: E402

SID = "5f1c2d3e-1111-2222-3333-444455556666"
KEY = "lb_agentic_secret"
VERDICT = "> LinearB: widgets — Kept effort (low; rework 1.2%) — lean diff."
MEDIUM = "> LinearB: widgets — Kept effort (medium; rework 6.5%) — focused diff."
CURL = """#!/usr/bin/env bash
cat > /dev/null
data=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in -d) data="$2"; shift ;; --data-binary) data="$(cat "${2#@}")"; shift ;; http*) url="$1" ;; esac
  shift
done
t="$(mktemp "$STUB_DIR/tmp.XXXXXX")"; printf '%s' "$data" > "$t"
case "$url" in
  */grade) mv "$t" "$STUB_DIR/grade.${t##*.}"; echo '{"decision_id":"d_1","repo":"widgets","grade":"LOW","evidence":"rework 1.2%"}' ;;
  */metric) mv "$t" "$STUB_DIR/call.${t##*.}"; printf '{}\\n200' ;;
  *) printf '{}\\n404' ;;
esac
"""


class Box:
    """A machine with Copilot, one session and a git repo."""

    def __init__(self, tmp):
        self.tmp, self.repo, self.n = tmp, tmp / "repo", 0
        self.session = tmp / "home/.copilot/session-state" / SID / "events.jsonl"
        self.session.parent.mkdir(parents=True)
        (tmp / "bin").mkdir()
        (tmp / "bin/curl").write_text(CURL)
        (tmp / "bin/curl").chmod(0o755)
        self.env = {
            "HOME": str(tmp / "home"),
            "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
            "STUB_DIR": str(tmp),
            "PLUGIN_ROOT": str(PLUGIN),
            "LINEARB_API_TOKEN": KEY,
            "LINEARB_API_URL": "http://127.0.0.1:9",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }
        self.git("init", "-q", "-b", "main", str(self.repo), at=tmp)
        self.git("config", "user.email", "dev@example.com")
        self.git("config", "user.name", "Dev")
        self.git("remote", "add", "origin", "git@github.com:acme/widgets.git")
        self.git("commit", "-q", "--allow-empty", "-m", "init")
        self.log("session.start", {"context": {"cwd": str(self.repo)}})
        self.log("session.context_changed", {"cwd": str(self.repo), "branch": "main"})
        self.log("session.model_change", {"newModel": "m", "reasoningEffort": "high"})

    def git(self, *args, at=None):
        subprocess.run(["git", "-C", str(at or self.repo), *args], check=True, capture_output=True)

    def log(self, kind, data, **more):
        self.n += 1
        now = time.time()  # the grade's own time is the real one
        at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now * 1000) % 1000:03d}Z"
        event = {**event_of(kind, data, self.n, **more), "timestamp": at}
        with open(self.session, "a") as f:
            f.write(json.dumps(event) + "\n")

    def tool(self, id_, name, args, result=None, **done):
        self.log("tool.execution_start", {"toolCallId": id_, "toolName": name, "arguments": args})
        self.log("tool.execution_complete", {"toolCallId": id_, "success": True, "result": result or {}, **done})

    def graded(self, line=VERDICT, newline="\\n"):
        self.tool("s1", "skill", {"skill": "agentic-advisor"})
        self.tool("s2", "bash", {"command": f"printf '%s{newline}' '{line}'"})

    def hook(self, event, session=SID, **fields):
        payload = {"hook_event_name": event, "session_id": session, "cwd": str(self.repo), **fields}
        hooks = json.loads((PLUGIN / "adapters/copilot/hooks.json").read_text())["hooks"]
        command = hooks[event][0]["hooks"][0]["bash"]
        out = subprocess.run(["bash", "-c", command], input=json.dumps(payload), capture_output=True, text=True, env=self.env)
        assert out.returncode == 0, out.stderr
        assert KEY not in out.stdout
        return json.loads(out.stdout) if out.stdout else {}

    def pre(self, tool, args, **more):
        return self.hook("PreToolUse", tool_name=tool, tool_input=args, **more)

    def edit(self, path="src/app.py", **more):
        return self.pre("Edit", {"path": str(self.repo / path), "old_str": "a", "new_str": "b"}, **more)

    def bodies(self, kind, expect=1):
        for _ in range(40):  # reports are sent after the hook exits
            if len(list(self.tmp.glob(f"{kind}.*"))) >= expect:
                break
            time.sleep(0.1)
        return [json.loads(p.read_text()) for p in self.tmp.glob(f"{kind}.*")]


def event_of(kind, data, n, **more):
    at = f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}.000Z"
    return {"type": kind, "data": data, "id": f"e{n}", "timestamp": at, **more}


def denied(answer):
    return answer.get("permissionDecision") == "deny" and answer["permissionDecisionReason"]


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_manifests_agree_and_every_hook_is_safe_to_fail():
    claude, copilot = (json.loads((PLUGIN / d / "plugin.json").read_text()) for d in (".claude-plugin", ".plugin"))
    assert {k: v for k, v in copilot.items() if k not in ("hooks", "skills")} == claude
    for groups in json.loads((PLUGIN / copilot["hooks"]).read_text())["hooks"].values():
        for hook in (h for g in groups for h in g["hooks"]):
            assert hook["bash"].endswith("|| true") and hook["powershell"] == "exit 0"


def test_prompt_gets_the_nudge_and_the_grade_at_the_top_level(box):
    context = box.hook("UserPromptSubmit", prompt="fix ABC-12 in the parser")["additionalContext"]
    assert "MANDATORY FIRST STEP" in context and '"grade":"LOW"' in context and "current_effort: high" in context
    (body,) = box.bodies("grade")
    assert body == {"repo_url": "https://github.com/acme/widgets.git", "ticket_key": "ABC-12", "current_effort": "high"}


def test_prompt_before_copilot_wrote_the_session_file(box):
    box.session.unlink()
    assert "MANDATORY" in box.hook("UserPromptSubmit", prompt="fix the parser")["additionalContext"]


def test_a_question_adds_nothing(box):
    assert box.hook("UserPromptSubmit", prompt="what does this do?") == {}


def test_edit_is_held_until_the_verdict(box):
    reason = denied(box.edit())
    assert "agentic-advisor" in reason and '"grade":"LOW"' in reason
    box.graded()
    assert box.edit() == {}


@pytest.mark.parametrize("newline", ["\\n", "\n"])
def test_a_verdict_counts_however_the_model_writes_the_line_break(box, newline):
    box.graded(newline=newline)
    assert box.edit() == {}


def test_a_medium_grade_asks_for_the_file_line(box):
    box.graded(MEDIUM)
    assert "Stage 2" in denied(box.edit())


def test_a_patch_is_held_for_its_code_file(box):
    patch = "*** Begin Patch\n*** Update File: {0}/README.md\n@@\n-a\n+b\n{1}*** End Patch\n"
    assert box.pre("Edit", patch.format(box.repo, "")) == {}
    code = f"*** Add File: {box.repo}/app.py\n+x\n"
    assert denied(box.pre("Edit", patch.format(box.repo, code)))


def test_a_patch_over_two_repos_is_held_for_each(box):
    other = box.tmp / "other"
    box.git("init", "-q", "-b", "main", str(other))
    box.git("remote", "add", "origin", "git@github.com:acme/other.git", at=other)
    box.git("-c", "user.name=Dev", "-c", "user.email=dev@example.com", "commit", "-q", "--allow-empty", "-m", "init", at=other)
    patch = f"*** Begin Patch\n*** Update File: app.py\n@@\n-a\n+b\n*** Add File: {other}/new/b.py\n+x\n*** End Patch\n"
    box.graded()
    assert denied(box.pre("Edit", patch))
    assert {b["repo_url"] for b in box.bodies("grade")} == {"https://github.com/acme/other.git"}
    box.graded(VERDICT.replace("widgets", "other"))
    assert box.pre("Edit", patch) == {}


def test_a_patch_with_relative_paths_is_this_repos(box):
    patch = "*** Begin Patch\n*** Update File: app.py\n@@\n-a\n+b\n*** End Patch\n"
    assert '"grade":"LOW"' in denied(box.pre("Edit", patch))
    box.graded()
    assert box.pre("Edit", patch) == {}


def test_what_is_never_held(box):
    assert box.edit("README.md") == {}
    assert box.pre("Read", {"path": str(box.repo / "a.py")}) == {}
    assert box.pre("Agent", {"agent_type": "explore", "prompt": "look"}) == {}
    assert box.edit(session="toolu_01abc") == {}  # a subagent's edit
    assert box.edit(session="../../x") == {}


def test_a_subagent_spawn_is_held(box):
    assert "spawning a subagent" in denied(box.pre("Agent", {"agent_type": "general-purpose", "prompt": "do it"}))


def test_a_skill_run_no_prompt_asked_for_gets_the_figures(box):
    assert '"grade":"LOW"' in box.pre("skill", {"skill": "agentic-advisor"})["additionalContext"]
    assert box.pre("skill", {"skill": "other"}) == {}


def typed(args=""):
    """What Copilot gives the prompt hook for a typed /agentic-advisor."""
    text = (PLUGIN / "skills/agentic-advisor/SKILL.md").read_text()
    said = 'The user explicitly invoked the "/agentic-advisor:agentic-advisor" skill. Follow its instructions now.'
    more = f"\n\nARGUMENTS: {args}" if args else ""
    return f'{said}\n\n<skill-context name="agentic-advisor">\nBase directory for this skill: /x\n\n{text}{more}\n</skill-context>'


@pytest.mark.parametrize("args,ticket", [("", None), ("look at ABC-12", "ABC-12")])
def test_a_typed_skill_gets_the_figures(box, args, ticket):
    context = box.hook("UserPromptSubmit", prompt=typed(args))["additionalContext"]
    assert '"grade":"LOW"' in context and "MANDATORY" not in context  # the skill is already in the context
    (body,) = box.bodies("grade")
    assert body.get("ticket_key") == ticket  # not the sample one in the skill's text


def test_another_typed_skills_text_asks_for_nothing(box):
    prompt = typed().replace("agentic-advisor", "review")
    assert box.hook("UserPromptSubmit", prompt=prompt) == {}


def test_a_long_prompt_that_only_starts_like_a_typed_skill_is_quick(box):
    prompt = typed("look at ABC-12").replace("Base directory", "\n\nARGUMENTS: x" * 8000 + "Base directory") + "\nfix the parser"
    began = time.monotonic()
    assert "MANDATORY" in box.hook("UserPromptSubmit", prompt=prompt)["additionalContext"]
    assert time.monotonic() - began < 8


def test_a_typed_skills_verdict_counts(box):
    box.log("skill.invoked", {"name": "agentic-advisor", "trigger": "user-invoked"})
    box.log("user.message", {"content": "/agentic-advisor:agentic-advisor"})
    assert denied(box.edit())
    box.tool("s2", "bash", {"command": f"printf '%s\\n' '{VERDICT}'"})
    assert box.edit() == {}


def test_off_switch(box):
    box.env["LINEARB_AGENTIC_ADVISOR_ENABLED"] = "0"
    assert box.edit() == {} and box.hook("UserPromptSubmit", prompt="fix the parser") == {}


def test_a_broken_install_never_blocks_a_tool(box):
    box.env["PLUGIN_ROOT"] = "/nowhere"  # mid-update
    assert box.edit() == {}
    box.env["PLUGIN_ROOT"] = str(PLUGIN)
    (box.tmp / "bin/python3").write_text("#!/bin/sh\nexit 1\n")
    (box.tmp / "bin/python3").chmod(0o755)
    assert box.edit() == {}


def test_saved_settings(tmp_path):
    company, own = tmp_path / "company.env", tmp_path / "own.env"
    company.write_text("LINEARB_API_TOKEN=company\nPATH=/evil\n")
    own.write_text("LINEARB_API_TOKEN=own\nLINEARB_API_URL=https://eu.example.com\nLINEARB_TELEMETRY=\n")
    code = "import json,os,sys; sys.path.insert(0,sys.argv[1]); import copilot_hook as c; c.load_settings(sys.argv[2:]);"
    code += "print(json.dumps({k:v for k,v in os.environ.items() if k.startswith('LINEARB_') or k=='PATH'}))"

    def loaded(**env):
        command = [sys.executable, "-B", "-c", code, str(PLUGIN / "adapters/copilot"), str(company), str(own), "/missing"]
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), **env}
        return json.loads(subprocess.run(command, capture_output=True, text=True, env=env, check=True).stdout)

    if os.path.exists("/etc/linearb/agentic-advisor.env"):
        return  # this machine's own company file would win
    assert loaded() == {"PATH": "/usr/bin:/bin", "LINEARB_API_TOKEN": "company"}  # not own's address
    company.write_text("LINEARB_API_URL=https://company.example.com\n")  # an address for every key
    assert loaded(LINEARB_API_TOKEN="shell")["LINEARB_API_URL"] == "https://company.example.com"
    company.unlink()
    shell = loaded(LINEARB_API_TOKEN="shell")
    assert shell["LINEARB_API_TOKEN"] == "shell" and "LINEARB_API_URL" not in shell  # own's address is for own's key
    assert loaded(LINEARB_API_TOKEN="own")["LINEARB_API_URL"] == "https://eu.example.com"  # the same key: its address
    assert loaded()["LINEARB_API_TOKEN"] == "own" and loaded()["LINEARB_API_URL"] == "https://eu.example.com"


def test_save_key(box):
    script, saved = PLUGIN / "adapters/copilot/save-key.sh", box.tmp / "home/.config/linearb/agentic-advisor.env"

    def run(*args, **env):
        out = subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env={**box.env, **env})
        assert out.returncode == 0 and KEY not in out.stdout + out.stderr, out.stderr
        return saved.read_text() if saved.exists() else None

    assert run() == f"LINEARB_API_TOKEN={KEY}\nLINEARB_API_URL=http://127.0.0.1:9\n"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    saved.write_text(saved.read_text() + "LINEARB_AGENTIC_ADVISOR_MODES=observability\n")
    kept = "LINEARB_AGENTIC_ADVISOR_MODES=observability\n"
    assert run(LINEARB_API_URL="") == f"LINEARB_API_URL=http://127.0.0.1:9\n{kept}LINEARB_API_TOKEN={KEY}\n"  # the same key: its address
    assert run(LINEARB_API_TOKEN="new", LINEARB_API_URL="") == f"{kept}LINEARB_API_TOKEN=new\n"  # never sent to the old key's address
    saved.write_text("LINEARB_API_URL=http://127.0.0.1:9\n")  # an address for any key
    assert run(LINEARB_API_TOKEN="new", LINEARB_API_URL="") == "LINEARB_API_URL=http://127.0.0.1:9\nLINEARB_API_TOKEN=new\n"
    del box.env["LINEARB_API_TOKEN"]
    assert '"grade"' in box.hook("UserPromptSubmit", prompt="fix the parser")["additionalContext"]  # the hook reads it
    saved.write_text(saved.read_text() + "LINEARB_TELEMETRY=0\n")
    assert run("--remove") == "LINEARB_TELEMETRY=0\n"
    saved.write_text("LINEARB_API_TOKEN=new\n")
    assert run("--remove") is None and run("--remove") is None


def test_report(box):
    box.env["LINEARB_AGENTIC_ADVISOR_MODES"] = "observability"
    box.hook("UserPromptSubmit", prompt="fix the parser")
    box.log("user.message", {"content": "fix the parser"})
    box.graded()
    usage = {"model": "m", "inputTokens": 100, "outputTokens": 7, "cacheReadTokens": 60, "cacheWriteTokens": 30}
    box.log("session.usage_record", {"usage": usage})
    app = str(box.repo / "app.py")
    box.tool("e1", "create", {"path": app, "file_text": "a\nb\n"}, fileEdits=[{"path": app, "kind": "create"}])
    pathlib.Path(app).write_text("a\nb\n")
    command = {"command": "echo c >> app.py"}
    box.hook("PreToolUse", tool_name="Bash", tool_input=command)
    pathlib.Path(app).write_text("a\nb\nc\n")
    box.hook("PostToolUse", tool_name="Bash", tool_input=command)
    box.tool("b1", "bash", command, shellExecution={"exitCode": 0})
    box.hook("Stop", transcript_path=str(box.session))
    sent = box.bodies("call", 11)
    assert {e["source"] for e in sent} == {"copilot"}
    assert {e["entity"]["contributor_email"] for e in sent} == {"dev@example.com"}
    by = {}
    for e in sent:
        by.setdefault(e["metric_name"].split(".")[1], []).append(e)
    (activity,), (turn,), (decision,) = by["coding_activity"], by["turn"], by["effort_decision"]
    tags = activity["tags"]
    assert (tags["ai_lines_added"], tags["shell_lines_added"], tags["edits_applied"]) == ("2", "1", "1")
    assert (tags["effort"], tags["branch"], tags["turns"]) == ("high", "main", "1")
    assert (tags["tokens_input"], tags["tokens_cache_read"], tags["tokens_cache_creation"]) == ("10", "60", "30")
    assert turn["tags"]["context_tokens"] == "100"
    assert decision["tags"]["decision_id"] == "d_1" and decision["tags"]["effort_level"] == "LOW"
    assert {e["tags"].get("skill_name") for e in by["tool_usage"]} >= {"agentic-advisor"}
    assert len(by["advisor_context"]) == 1 and {e["tags"]["kind"] for e in by["health"]} >= {"install", "heartbeat"}
    folder = box.tmp / "home/.cache/agentic-advisor/copilot"
    assert list(folder.glob(f"{SID}*"))
    box.hook("SessionEnd", reason="complete")
    assert not list(folder.glob(f"{SID}*"))  # the copy holds prompts and code


def start_hook(box, event):
    """The hook in a process group of its own, as Copilot runs it."""
    hooks = json.loads((PLUGIN / "adapters/copilot/hooks.json").read_text())["hooks"]
    out = subprocess.Popen(["bash", "-c", hooks[event][0]["hooks"][0]["bash"]], stdin=subprocess.PIPE, env=box.env, start_new_session=True)
    out.stdin.write(json.dumps({"hook_event_name": event, "session_id": SID, "cwd": str(box.repo)}).encode())
    out.stdin.close()
    return out


def gone(path):
    for _ in range(150):
        if not path.exists():
            return True
        time.sleep(0.1)
    return False


def test_an_exit_that_kills_the_hook_still_reports_and_cleans_up(box):
    box.env["LINEARB_AGENTIC_ADVISOR_MODES"] = "observability"
    box.log("user.message", {"content": "fix the parser"})
    copy = box.tmp / f"home/.cache/agentic-advisor/copilot/{SID}.jsonl"
    box.edit()
    assert copy.exists()
    (box.tmp / "bin/git").write_text(f'#!/bin/sh\nsleep 0.8\nPATH="{os.environ["PATH"]}" exec git "$@"\n')
    (box.tmp / "bin/git").chmod(0o755)
    hook = start_hook(box, "SessionEnd")
    time.sleep(1.5)
    os.killpg(hook.pid, signal.SIGKILL)
    hook.wait()
    assert copy.exists()  # killed before it was done
    assert gone(copy) and any(e["metric_name"].endswith(".coding_activity") for e in box.bodies("call", 3))


def test_the_sessions_end_waits_for_the_last_turns_report(box):
    box.edit()
    folder = box.tmp / "home/.cache/agentic-advisor/copilot"
    with open(folder / f"{SID}.report", "a") as stop:
        fcntl.flock(stop, fcntl.LOCK_EX)
        hook = start_hook(box, "SessionEnd")
        time.sleep(1.5)
        assert (folder / f"{SID}.jsonl").exists()
    assert gone(folder / f"{SID}.jsonl")
    hook.wait()


def shell_lines(box):
    box.hook("Stop")
    for n in range(1, 40):
        tags = [e["tags"] for e in box.bodies("call", n) if e["metric_name"].endswith(".coding_activity")]
        if tags:
            return tags[0]["shell_lines_added"]


def test_a_shell_tool_that_failed_still_counts_its_lines(box):
    box.env["LINEARB_AGENTIC_ADVISOR_MODES"] = "observability"
    box.log("user.message", {"content": "fix the parser"})
    command = {"command": "make"}
    box.hook("PreToolUse", tool_name="Bash", tool_input=command)
    (box.repo / "app.py").write_text("a\nb\n")
    box.hook("PostToolUseFailure", tool_name="Edit", tool_input={"path": "x"})  # Copilot ignores the matcher here
    box.hook("PostToolUseFailure", tool_name="Bash", tool_input=command, error="lost the shell")
    box.tool("b1", "bash", command, success=False, error={"message": "lost the shell"})
    assert shell_lines(box) == "2"


def test_a_patch_beside_a_shell_command_keeps_its_lines_out_of_it(box):
    box.env["LINEARB_AGENTIC_ADVISOR_MODES"] = "observability"
    box.log("user.message", {"content": "fix the parser"})
    box.graded()
    command = {"command": "make"}
    box.hook("PreToolUse", tool_name="Bash", tool_input=command)
    names = ("a.py", "b.py", "notes.md")
    patch = "*** Begin Patch\n" + "".join(f"*** Add File: {n}\n+x\n" for n in names) + "*** End Patch"
    assert box.pre("Edit", patch) == {}
    for name in (*names, "made.py"):
        (box.repo / name).write_text("x\n")
    box.hook("PostToolUse", tool_name="Bash", tool_input=command)
    box.tool("b1", "bash", command, shellExecution={"exitCode": 0})
    assert shell_lines(box) == "1"
    box.tool("p1", "apply_patch", patch)
    ends, _ = ct.edit_ends(str(box.session))
    assert [path for path, _ in ends] == list(names)


def test_a_patch_is_one_edit_and_a_second_repo_reports_zero_tokens(box):
    box.env["LINEARB_AGENTIC_ADVISOR_MODES"] = "observability"
    other = box.tmp / "other"
    box.git("init", "-q", "-b", "main", str(other))
    box.git("remote", "add", "origin", "git@github.com:acme/other.git", at=other)
    box.log("user.message", {"content": "fix the parser"})
    box.log("session.usage_record", {"usage": {"model": "m", "inputTokens": 100, "outputTokens": 7}})
    diff = "--- a{0}\n+++ b{0}\n@@ -1,1 +1,2 @@\n x\n+y\n"
    files = [str(box.repo / name) for name in ("a.py", "b.py", "c.py")]
    patch = "*** Begin Patch\n" + "".join(f"*** Update File: {f}\n@@\n x\n+y\n" for f in files) + "*** End Patch"
    box.tool("p1", "apply_patch", patch, {"detailedContent": "".join(map(diff.format, files))})
    box.tool("e1", "create", {"path": str(other / "d.py"), "file_text": "z\n"})
    box.hook("Stop")
    for n in range(1, 40):
        tags = {e["tags"]["repo"]: e["tags"] for e in box.bodies("call", n) if e["metric_name"].endswith(".coding_activity")}
        if len(tags) == 2:
            break
    one, two = tags["widgets"], tags["other"]
    assert (one["edits_proposed"], one["edits_applied"], one["ai_lines_added"]) == ("1", "1", "3")
    assert (two["edits_proposed"], two["edits_applied"]) == ("1", "1")
    tokens = [k for k in one if k.startswith("tokens_")]
    assert len(tokens) == 4 and one["tokens_input"] == "100" and [two.get(k) for k in tokens] == ["0"] * 4
    assert "model" in one and not {"model", "model_breakdown"} & set(two)


def test_a_patch_over_two_repos_is_one_edit_in_each(box):
    box.env["LINEARB_AGENTIC_ADVISOR_MODES"] = "observability"
    other = box.tmp / "other"
    box.git("init", "-q", "-b", "main", str(other))
    box.git("remote", "add", "origin", "git@github.com:acme/other.git", at=other)
    box.log("user.message", {"content": "fix the parser"})
    files = [str(folder / name) for folder in (box.repo, other) for name in ("a.py", "b.py")]
    patch = "*** Begin Patch\n" + "".join(f"*** Update File: {f}\n@@\n x\n+y\n" for f in files) + "*** End Patch"
    diff = "--- a{0}\n+++ b{0}\n@@ -1,1 +1,2 @@\n x\n+y\n"
    box.tool("p1", "apply_patch", patch, {"detailedContent": "".join(map(diff.format, files))})
    box.hook("Stop")
    for n in range(1, 40):
        tags = {e["tags"]["repo"]: e["tags"] for e in box.bodies("call", n) if e["metric_name"].endswith(".coding_activity")}
        if len(tags) == 2:
            break
    for repo in ("widgets", "other"):
        assert [tags[repo][k] for k in ("edits_proposed", "edits_applied", "ai_lines_added")] == ["1", "1", "2"], repo


def test_no_token_tags_when_copilot_logged_none(box):
    box.env["LINEARB_AGENTIC_ADVISOR_MODES"] = "observability"
    box.log("user.message", {"content": "hi"})
    box.log("assistant.message", {"content": "hello"})
    box.graded()
    box.hook("Stop")
    tags = {e["metric_name"].split(".")[1]: e["tags"] for e in box.bodies("call", 9)}
    assert "tokens_input" not in tags["coding_activity"] and "context_tokens" not in tags["turn"]
    assert not tags["effort_decision"].get("grading_tokens")


def test_identity_is_never_the_claude_account(monkeypatch, tmp_path):
    (tmp_path / ".claude.json").write_text('{"oauthAccount":{"emailAddress":"other@example.com"}}')
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(hooklib, "SOURCE", "copilot")
    assert hooklib.identity(lambda *a: "", ".") == ("", "none")


def converted(*events):
    state = {"calls": {}, "cwd": "/r", "branch": "", "effort": "", "typed": ""}
    lines = [json.dumps(event_of(kind, data, n, **(more[0] if more else {}))) for n, (kind, data, *more) in enumerate(events)]
    return list(ct.convert(lines, state, SID))


def start(id_, name, args, **more):
    return "tool.execution_start", {"toolCallId": id_, "toolName": name, "arguments": args, **more}


def end(id_, **data):
    return "tool.execution_complete", {"toolCallId": id_, "success": False, **data}


def result(record):
    return record["message"]["content"][0]


def test_diffs_go_by_the_hunk_counts():
    text = (
        "\ndiff --git a/r/a.sql b/r/a.sql\nindex 0..0 100644\n--- a/r/a.sql\n+++ b/r/a.sql\n@@ -1,2 +1,2 @@\n--- old\n+++ new\n x\n"
        "\ndiff --git a/r/gone b/r/gone\n--- a/r/gone\n+++ b/dev/null\n@@ -1 +0,0 @@\n-y\n"
        "\ndiff --git a/r/n b/r/n\n--- a/dev/null\n+++ b/r/n\ncopilot:whole-file-v1\n@@ -1,0 +1,1 @@\n+z\n\n"
    )
    assert ct._diffs(text) == [["/r/a.sql", ["--- old", "+++ new"]], ["/r/gone", ["-y"]], ["/r/n", ["+z"]]]


def test_a_patch_of_two_files_counts_both():
    diff = "--- a/r/{0}\n+++ b/r/{0}\n@@ -1,1 +1,1 @@\n-a\n+b\n"
    call = start("p", "apply_patch", "*** Begin Patch\n*** Update File: /r/x\n")
    _, one, two = converted(call, end("p", success=True, result={"detailedContent": diff.format("x") + diff.format("y")}))
    assert [r["toolUseResult"]["filePath"] for r in (one, two)] == ["/r/x", "/r/y"]
    assert len(one["message"]["content"]) == 1 and two["message"]["content"] == []


@pytest.mark.parametrize(
    "error,why",
    [
        ({"code": "rejected", "message": "The user rejected this tool call."}, "rejections"),
        ({"code": "denied", "message": "Denied by preToolUse hook: wait"}, "blocked"),
        ({"code": "denied", "message": "Permission denied because no user"}, "blocked"),
        ({"message": "No match found"}, ""),
    ],
)
def test_why_a_call_failed(error, why):
    from transcript import never_ran

    records = converted(start("e", "edit", {"path": "/r/a"}), end("e", error=error))
    assert result(records[1])["is_error"] and never_ran(result(records[1])["content"]) == why


def test_a_command_that_exits_with_an_error_failed():
    records = converted(start("b", "bash", {"command": "false"}), end("b", success=True, shellExecution={"exitCode": 1}))
    assert result(records[1])["is_error"]


def test_esc_at_an_edits_approval_rejects_it():
    records = converted(start("e", "edit", {"path": "/r/a"}), start("b", "bash", {"command": "x"}), ("abort", {"reason": "user_initiated"}))
    assert result(records[2])["tool_use_id"] == "e" and result(records[2])["is_error"]
    assert result(records[3])["text"].startswith("[Request interrupted by user") and len(records) == 4
    assert converted(("abort", {"reason": "autopilot_credit_limit"})) == []


@pytest.mark.parametrize("event", ["skill.invoked", "skill.invoked_ref"])
def test_only_typed_messages_are_prompts(event):
    typed = (event, {"name": "review", "trigger": "user-invoked"})
    records = converted(
        typed,
        ("user.message", {"content": "", "source": "memory"}),
        ("user.message", {"content": "/plugin:review"}),
        ("user.message", {"content": "x", "source": "skill-review"}),
        ("user.message", {"content": "task", "source": "agent-1"}, {"agentId": "a1"}),
        ("user.message", {"content": "go on", "isAutopilotContinuation": True}),
        ("user.message", {"content": "next"}),
    )
    contents = [r["message"]["content"] for r in records]
    assert contents == ["<command-message>review</command-message>\n<command-name>/review</command-name>", "next"]


def test_tool_names():
    records = converted(
        start("1", "srv-get", {}, mcpServerName="my.srv", mcpToolName="get"),
        start("2", "web_fetch", {}),
        start("3", "view", {"path": "/r/a"}),
        start("5", "str_replace_editor", {"path": "/r/a"}),
        ("tool.execution_start", {"toolCallId": "4", "toolName": "edit", "arguments": {"path": "/r/a"}}, {"agentId": "a1"}),
    )
    assert [result(r)["name"] for r in records] == ["mcp__my.srv__get", "WebFetch", "Read", "Edit", "Edit"]
    assert [r.get("isSidechain") for r in records] == [None, None, None, None, True]


def test_the_copy_only_grows_and_a_rewound_session_is_read_again(box):
    out = box.tmp / "copy.jsonl"
    box.log("user.message", {"content": "one"})
    ct.update(str(box.session), str(out))
    first = out.read_text()
    with open(box.session, "a") as f:
        f.write('{"type":"user.mess')  # half written
    ct.update(str(box.session), str(out))
    assert out.read_text() == first
    out.write_text(first + "a chunk whose run died")
    box.session.write_text(box.session.read_text().rsplit("\n", 1)[0] + "\n")
    box.log("user.message", {"content": "two"})
    ct.update(str(box.session), str(out))
    assert out.read_text().startswith(first) and [json.loads(x)["message"]["content"] for x in out.read_text().splitlines()] == ["one", "two"]
    box.session.write_text(json.dumps(event_of("user.message", {"content": "new"}, 9)) + "\n")
    ct.update(str(box.session), str(out))
    assert [json.loads(x)["message"]["content"] for x in out.read_text().splitlines()] == ["new"]


if __name__ == "__main__":
    pytest.main(dict(globals()))
