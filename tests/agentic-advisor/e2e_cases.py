"""One coding session per agent, through the hooks its real install sets up, with a stubbed curl. Run with python3.

An agent is a subclass of Agent: how it installs, which hook commands it runs, and how it writes its session log. The
session itself (test_session) and what it's compared with are the same for all, so a new agent adds a class and a golden.
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import time

import mini_pytest as pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins/agentic-advisor"
GOLDEN = pathlib.Path(__file__).resolve().parent / "golden"
UPDATE = os.environ.get("UPDATE_GOLDEN")
KEY = "lb_agentic_secret"
VERDICT = "> LinearB: widgets — Kept effort (medium; rework 6.5%) — focused diff."
STAGE_2 = "> LinearB phase 2 — app.py: ~4 lines rewritten/90d over 2 commits — tests here."
GRADE = {"decision_id": "d_1", "repo": "widgets", "grade": "MEDIUM", "evidence": "rework 6.5%"}
CURL = """#!/usr/bin/env bash
stdin="$(cat)"; data=""; url=""; key=no
case "$stdin" in *KEY*) key=yes ;; esac
for a in "$@"; do case "$a" in *KEY*) key=LEAKED ;; esac; done   # process lists show arguments
while [ $# -gt 0 ]; do
  case "$1" in -d) data="$2"; shift ;; --data-binary) data="$(cat "${2#@}")"; shift ;; http*) url="$1" ;; esac
  shift
done
t="$(mktemp "$STUB_DIR/tmp.XXXXXX")"
jq -n --arg url "$url" --arg key "$key" --arg data "$data" '{url: $url, key: $key, data: $data}' > "$t"
case "$url" in
  */grade) echo 'GRADE' ;;
  */settings) printf '{"observability":true,"effort_optimization":true}\\n200' ;;
  */metric) printf '{}\\n200' ;;
  *) printf 200 ;;
esac
mv "$t" "$STUB_DIR/call.${t##*.}"
""".replace("KEY", KEY).replace("GRADE", json.dumps(GRADE))
# Different on every run, whatever the code does.
CHANGING = {"event_uuid", "active_time_s", "duration_ms", "duration_s", "grading_duration_s", "session_id", "os", "os_version", "python"}

AT_STOP = ("agentic_advisor.effort_decision", "agentic_advisor.coding_activity", "agentic_advisor.turn", "agentic_advisor.health")


class Agent:
    """A machine with one agent, this plugin installed in it, and a git repo."""

    name = ""
    names = {}  # Claude's tool name -> this agent's
    env = {}

    def __init__(self, tmp):
        self.tmp, self.home, self.repo, self.calls = tmp, tmp / "home", tmp / "repo", 0
        for folder in ("home", "bin", "sent", "repo/src"):
            (tmp / folder).mkdir(parents=True)
        for program, text in (("curl", CURL), ("kiro-cli", "#!/bin/sh\necho '{\"account\":null}'\n")):
            (tmp / "bin" / program).write_text(text)
            (tmp / "bin" / program).chmod(0o755)
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
            "STUB_DIR": str(tmp / "sent"),
            "LINEARB_API_URL": "http://127.0.0.1:9",  # nothing listens there, should a test ever reach the real curl
            "GIT_CONFIG_GLOBAL": "/dev/null",
            **self.env,
        }
        self.app = self.repo / "src/app.py"
        self.app.write_text("a = 1\n")
        for command in (
            "init -q -b main",
            "config user.email dev@example.com",
            "config user.name Dev",
            "remote add origin git@github.com:acme/widgets.git",
            "add .",
            "commit -qm init",
        ):
            self.run(["git", "-C", str(self.repo), *command.split()])
        self.install()
        self.start()

    def run(self, command, **options):
        return subprocess.run(command, env=self.env, capture_output=True, text=True, check=True, **options)

    def fire(self, event, tool="", args=None, **fields):
        """Runs the installed hooks for this event -> what they answered, None for nothing."""
        tool = self.names.get(tool, tool)
        payload = {"hook_event_name": event, "session_id": self.sid, "cwd": str(self.repo), **self.payload(), **fields}
        if tool:
            payload.update(tool_name=tool, tool_input=args)
        answers = []
        for matcher, command in self.hooks(event):
            if tool and matcher and not re.fullmatch(matcher, tool):
                continue
            out = subprocess.run(["bash", "-c", command], input=json.dumps(payload), capture_output=True, text=True, env=self.env)
            if out.returncode or out.stdout or out.stderr:
                answers.append({"exit": out.returncode, "stdout": parsed(out.stdout), "stderr": out.stderr})
        return answers or None

    def payload(self):
        return {}

    def hooks_of(self, file, field):
        entries = json.loads(file.read_text())["hooks"]
        return lambda event: [(e.get("matcher"), h[field]) for e in entries.get(event, []) for h in e["hooks"]]

    def stamp(self):
        now = time.time()
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now * 1000) % 1000:03d}Z"

    def write(self, record):
        with open(self.session, "a") as f:
            f.write(json.dumps(record) + "\n")

    def call_id(self):
        self.calls += 1
        return f"call{self.calls}"

    def sent(self, *expected):
        """Every request, once these came and no more arrive: reports are sent after a hook exits."""
        seen, quiet = -1, 0
        for _ in range(300):
            files = list((self.tmp / "sent").glob("call.*"))
            came = "".join(f.read_text() for f in files)
            quiet = quiet + 1 if len(files) == seen and all(e in came for e in expected) else 0
            if quiet >= 15:
                break
            seen = len(files)
            time.sleep(0.2)
        return [json.loads(f.read_text()) for f in files]


class Claude(Agent):
    name, sid = "claude", "0b5d1a2e-1111-2222-3333-444455556666"
    env = {"LINEARB_API_TOKEN": KEY, "LINEARB_AGENTIC_ADVISOR_MODES": "all"}

    def install(self):
        """The marketplace names the plugin's folder; Claude Code copies it and runs hooks/hooks.json."""
        self.env["CLAUDE_PLUGIN_ROOT"] = str(copied(self.tmp / "claude plugins/agentic-advisor"))
        self.hooks = self.hooks_of(pathlib.Path(self.env["CLAUDE_PLUGIN_ROOT"]) / "hooks/hooks.json", "command")

    def start(self):
        self.session = self.tmp / f"{self.sid}.jsonl"
        self.session.touch()

    def payload(self):
        return {"transcript_path": str(self.session), "effort": {"level": "medium"}}

    def log(self, role, content, **more):
        base = {"timestamp": self.stamp(), "cwd": str(self.repo), "sessionId": self.sid, "gitBranch": "main"}
        extra = {"id": f"m{self.calls}", "model": "m", "usage": {"input_tokens": 10, "output_tokens": 5}} if role == "assistant" else {}
        self.write({**base, "type": role, "message": {"role": role, "content": content, **extra}, **more})

    def says_user(self, text):
        self.log("user", text)

    def tool(self, name, args, result="", **outcome):
        id_ = self.call_id()
        self.log("assistant", [{"type": "tool_use", "id": id_, "name": name, "input": args}])
        self.log("user", [{"type": "tool_result", "tool_use_id": id_, "content": result}], toolUseResult=outcome)

    def grades(self):
        self.tool("Skill", {"skill": "agentic-advisor:agentic-advisor"})
        self.tool("Bash", {"command": 'curl -fsS "$LB/api/v1/agentic-advisor/grade" -d "$body"'}, json.dumps(GRADE))

    def edits(self, old, new):
        patch = [{"lines": [f"-{old}", f"+{new}"]}]
        self.tool("Edit", self.edit_args(old, new), "ok", filePath=str(self.app), structuredPatch=patch)

    def ran(self, command, added):
        files = [{"filePath": str(self.app), "hunks": [{"lines": [f"+{added}"]}]}] if added else []
        self.tool("Bash", {"command": command}, "", **({"bashEditDiff": {"files": files}} if files else {}))

    def edit_args(self, old, new):
        return {"file_path": str(self.app), "old_string": old, "new_string": new}


class Kiro(Agent):
    name, sid = "kiro", "sess_0b5d1a2e-1111-2222-3333-444455556666"
    names = {"Edit": "str_replace", "Bash": "execute_bash", "Read": "read_file"}

    def install(self):
        """The command of our setup instructions, on a clone. The key and mode are saved; Kiro's shell has neither."""
        self.install_with("--observability", "--token", LINEARB_API_TOKEN=KEY)

    def install_with(self, *flags, **env):
        self.kiro = self.home / ".kiro"
        script = PLUGIN / "kiro/install.sh"
        subprocess.run([str(script), *flags], env={**self.env, **env}, check=True, capture_output=True)

    def hooks(self, event):
        found = json.loads((self.kiro / "hooks/agentic-advisor.json").read_text())["hooks"]
        return [(h.get("matcher"), h["action"]["command"]) for h in found if h["trigger"] == event]

    def start(self):
        self.session = self.kiro / "sessions/9f8e7d6c5b4a3921" / self.sid / "messages.jsonl"
        self.session.parent.mkdir(parents=True)
        self.session.touch()
        (self.session.parent / "session.json").write_text(json.dumps({"workspacePaths": [str(self.repo)]}))

    def log(self, **payload):
        self.write({"id": "r", "timestamp": self.stamp(), "payload": payload})

    def says_user(self, text):
        self.log(type="user", content=text)

    def tool(self, name, args, result="", **more):
        id_ = self.call_id()
        self.log(type="tool_call", toolCallId=id_, toolName=name, args=args)
        self.log(type="tool_result", toolCallId=id_, success=True, content=result, **more)

    def grades(self):
        self.tool("load_resource", {"id": "skill::agentic-advisor"})

    def edits(self, old, new):
        original, modified = (self.snapshot(f"{side}{self.calls}", text) for side, text in (("b", old), ("a", new)))
        checkpoint = {"kiro": {"checkpoint": {"original": original, "modified": modified}}}
        self.tool("str_replace", self.edit_args(old, new), "ok", kind="edit", filePath=str(self.app), _meta=checkpoint)

    def snapshot(self, name, text):
        copy = self.session.parent / "snapshots" / name / "src/app.py"
        copy.parent.mkdir(parents=True)
        copy.write_text(text + "\n")
        return f"kiro-snapshot-v2://{self.sid}:{name}/?originalPath%3Dsrc/app.py"

    def ran(self, command, added):
        self.tool("execute_bash", {"command": command})

    def edit_args(self, old, new):
        return {"path": str(self.app), "oldStr": old, "newStr": new}


class Copilot(Agent):
    name, sid = "copilot", "5f1c2d3e-1111-2222-3333-444455556666"

    def install(self):
        """`copilot plugin install` copies the plugin's folder; .plugin/plugin.json names the hooks. The key is saved
        with save-key.sh, and the org's own setting turns observability on."""
        plugin = copied(self.home / ".copilot/installed-plugins/linearb-ai/agentic-advisor")
        self.env["PLUGIN_ROOT"] = str(plugin)
        self.hooks = self.hooks_of(plugin / json.loads((plugin / ".plugin/plugin.json").read_text())["hooks"], "bash")
        (save_key,) = plugin.rglob("save-key.sh")
        subprocess.run([str(save_key)], env={**self.env, "LINEARB_API_TOKEN": KEY}, check=True, capture_output=True)

    def start(self):
        self.session = self.home / ".copilot/session-state" / self.sid / "events.jsonl"
        self.session.parent.mkdir(parents=True)
        self.log("session.start", context={"cwd": str(self.repo), "branch": "main"}, reasoningEffort="medium")

    def log(self, kind, **data):
        self.write({"type": kind, "id": f"e{self.calls}", "timestamp": self.stamp(), "data": data})

    def says_user(self, text):
        self.log("user.message", content=text)
        self.log("session.usage_record", usage={"model": "m", "inputTokens": 100, "outputTokens": 7, "cacheReadTokens": 60})

    def tool(self, name, args, result="", **more):
        id_ = self.call_id()
        self.log("tool.execution_start", toolCallId=id_, toolName=name, arguments=args)
        self.log("tool.execution_complete", toolCallId=id_, success=True, result={"content": "ok", "detailedContent": result}, **more)

    def grades(self):
        self.tool("skill", {"skill": "agentic-advisor"})

    def edits(self, old, new):
        diff = f"--- a{self.app}\n+++ b{self.app}\n@@ -1,1 +1,1 @@\n-{old}\n+{new}\n"
        self.tool("edit", self.edit_args(old, new), diff)

    def ran(self, command, added):
        self.tool("bash", {"command": command}, shellExecution={"exitCode": 0})

    def edit_args(self, old, new):
        return {"path": str(self.app), "old_str": old, "new_str": new}


def copied(folder):
    shutil.copytree(PLUGIN, folder, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    return folder


def parsed(text):
    try:
        return json.loads(text)
    except ValueError:
        return text


def play(agent):
    """The session: ask, try to edit too early, grade, edit, edit with a shell command, end -> each step's answers."""
    steps, edit = [], agent.edit_args("a = 1", "a = 2")

    def step(what, *event, **fields):
        steps.append([what, agent.fire(*event, **fields)])

    def prints(what, line):
        call = {"command": f"printf '%s\\n' '{line}'"}
        step(f"{what} starts", "PreToolUse", "Bash", call)
        step(f"{what} printed", "PostToolUse", "Bash", call, tool_response={"stdout": line})
        agent.ran(call["command"], "")

    agent.says_user("fix ABC-123 in the parser")
    step("prompt", "UserPromptSubmit", prompt="fix ABC-123 in the parser")
    agent.sent("/settings")  # the org's settings are fetched in the background
    step("read", "PreToolUse", "Read", {"file_path": str(agent.app), "path": str(agent.app)})
    step("edit before the grade", "PreToolUse", "Edit", edit)
    agent.grades()
    prints("verdict", VERDICT)
    step("edit before the file's line", "PreToolUse", "Edit", edit)
    prints("file's line", STAGE_2)
    step("edit", "PreToolUse", "Edit", edit)
    agent.app.write_text("a = 2\n")
    agent.edits("a = 1", "a = 2")
    command = "echo 'b = 3' >> src/app.py"
    step("shell edit starts", "PreToolUse", "Bash", {"command": command})
    agent.app.write_text("a = 2\nb = 3\n")
    step("shell edit ends", "PostToolUse", "Bash", {"command": command}, tool_response={"stdout": ""})
    agent.ran(command, "b = 3")
    step("turn ends", "Stop")
    agent.sent(*AT_STOP)
    step("session ends", "SessionEnd", reason="exit")
    return steps


def reports(agent):
    """What LinearB got, in a stable order, without what differs on every run."""
    metrics, others = [], []  # lists: a report sent twice must show
    for request in agent.sent(*AT_STOP):
        assert request["key"] == "yes", f"{request['url']}: the key must be sent, and only on stdin"
        path = request["url"].split("/", 3)[-1]
        body = parsed(request["data"])
        if path == "v1/metrics":  # Kiro's collector
            others.extend(collected(body))
            continue
        if not path.endswith("report/metric"):
            others.append(f"{path} {json.dumps(body, sort_keys=True)}" if path.endswith("grade") else path)
            continue
        for event in body if isinstance(body, list) else [body]:
            tags = {k: v for k, v in event["tags"].items() if k not in CHANGING}
            kept = {k: v for k, v in event.items() if k not in ("timestamp", "tags")}
            if event["metric_name"].endswith(".turn"):
                kept.pop("value")  # its seconds
            metrics.append({**kept, "tags": tags})
    return sorted(metrics, key=lambda m: json.dumps(m, sort_keys=True)), sorted(others)


def collected(body):
    """An OTLP request's points, one line each. Times and durations left out."""
    for resource in body["resourceMetrics"]:
        about = attributes(resource["resource"])
        for metric in (m for scope in resource["scopeMetrics"] for m in scope["metrics"]):
            for point in next(v for v in metric.values() if isinstance(v, dict))["dataPoints"]:
                value = "" if re.search("time|duration|seconds", metric["name"]) else point.get("asInt", point.get("asDouble"))
                yield f"v1/metrics {metric['name']} {value} {attributes(point)} {about}"


def attributes(of):
    found = {a["key"]: next(iter(a["value"].values())) for a in of.get("attributes", []) if a["key"] not in CHANGING}
    return json.dumps(found, sort_keys=True)


def recorded(agent):
    steps = play(agent)
    metrics, others = reports(agent)
    left = sorted(str(p.relative_to(agent.home)) for p in (agent.home / ".cache").rglob("*") if p.is_file())
    found = json.dumps({"steps": steps, "requests": others, "metrics": metrics, "files left": left}, indent=1, ensure_ascii=False)
    version = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())["version"]
    for text, name in ((str(agent.tmp), "<box>"), (str(ROOT), "<clone>"), (version, "<version>"), (agent.sid, "<session>")):
        found = found.replace(text, name)
    return re.sub(r"(?<![0-9a-zA-Z])[0-9a-f]{12,64}(?![0-9a-zA-Z])|\b\d{13,}\b", "<id>", found) + "\n"


def compare(agent, update=UPDATE):
    file, found = GOLDEN / f"{agent.name}.json", recorded(agent)
    if update:
        file.write_text(found)
    if found != file.read_text():
        got = agent.tmp / "found.json"
        got.write_text(found)
        diff = subprocess.run(["diff", "-u", str(file), str(got)], capture_output=True, text=True).stdout
        raise AssertionError(f"{agent.name} changed (if you meant it: UPDATE_GOLDEN=1):\n{diff[:4000]}")


@pytest.mark.parametrize("agent", [Claude, Kiro, Copilot])
def test_session(agent, tmp_path):
    compare(agent(tmp_path))


def test_kiro_update_from_the_old_folders(tmp_path):
    """Until 1.17.2 the installed kiro/ was a real folder, with the saved key and mode in it."""
    agent = Kiro(tmp_path)
    installed = agent.kiro / "agentic-advisor"
    command = agent.hooks("UserPromptSubmit")
    (installed / "kiro").unlink()
    (installed / "adapters/kiro").rename(installed / "kiro")
    shutil.rmtree(installed / "adapters")
    agent.install_with()  # no flags and no key: both must survive
    assert agent.hooks("UserPromptSubmit") == command  # sessions open during the update keep running this path
    token = installed / "kiro/token"
    assert token.read_text().strip() == KEY and token.stat().st_mode & 0o777 == 0o600
    assert (installed / "kiro/modes").read_text().strip() == "observability"
    compare(agent, update=False)  # an updated install behaves like a new one
    subprocess.run([str(installed / "kiro/install.sh"), "--uninstall"], env=agent.env, check=True, capture_output=True)
    assert not installed.exists() and not (agent.kiro / "hooks/agentic-advisor.json").exists()


def test_kiro_counts_each_shell_command_by_its_own_lines(tmp_path):
    agent = Kiro(tmp_path)
    agent.says_user("add settings")
    agent.fire("UserPromptSubmit", prompt="add settings")
    agent.sent("/settings")  # observability is on from here
    for command, text in (("one", "b\n"), ("two", "b\nc\nd\ne\n")):
        agent.fire("PreToolUse", "Bash", {"command": command})
        agent.app.write_text("a = 1\n" + text)
        agent.fire("PostToolUse", "Bash", {"command": command}, tool_response={"stdout": ""})
    agent.ran("two", "")  # Kiro hasn't logged the first command yet
    agent.fire("Stop")
    metrics = [parsed(r["data"]) for r in agent.sent("agentic_advisor.coding_activity") if r["url"].endswith("/metric")]
    (activity,) = [m for m in metrics if m["metric_name"] == "agentic_advisor.coding_activity"]
    assert activity["tags"]["shell_lines_added"] == "3"


def test_kiro_deletes_old_session_copies_only(tmp_path):
    agent = Kiro(tmp_path)
    copies = agent.home / ".cache/agentic-advisor/kiro"
    agent.says_user("hi")
    agent.fire("Stop")
    old, recent = copies / "sess_old.shell.d/objects/x", copies / "sess_recent.jsonl"
    old.parent.mkdir(parents=True)
    for file, days in ((old, 9), (recent, 7)):
        file.write_text("")
        os.utime(file, (time.time() - days * 86400,) * 2)
    agent.fire("Stop")
    assert recent.exists() and not old.exists()


if __name__ == "__main__":
    pytest.main(dict(globals()))
