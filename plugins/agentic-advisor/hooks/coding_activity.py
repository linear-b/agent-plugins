"""Coding-activity collector: turns the transcript lines written since the last flush into one
agentic_advisor.coding_activity event per repo. Counts only, never paths, code or prompts. Stdlib only.

Usage: coding_activity.py <transcript> <state_file> <plugin_version> <effort> -> one JSON payload per line.
"""

import calendar
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter, defaultdict

sys.dont_write_bytecode = True  # no __pycache__ in the installed plugin
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python3 -I leaves the script's folder out
from shell_command import ShellCommand  # noqa: E402

METRIC_NAME = "agentic_advisor.coding_activity"
SOURCE = os.environ.get("AGENTIC_ADVISOR_SOURCE") or "claude-code"  # the Kiro adapter sets "kiro"
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SUBAGENT_TOOLS = {"Task", "Agent"}
REJECTED = ("User rejected tool use", "doesn't want to proceed with this tool use")
HOOK_BLOCKED = "hook error"  # a hook denied the call before anyone saw it: not a proposed edit
# The same, but not a command that ran and printed "hook error".
HOOK_MESSAGE = re.compile(r"\s*(?:\w+:\S+ hook error|Permission (?:for|to) |The server-side auto mode classifier )")
INTERRUPTED = "[Request interrupted by user"  # Esc mid-turn; Claude Code records it as a user message
MAX_GAP_S = 300  # a longer pause between records is idle time, not activity
MAX_CARRIED_CALLS = 200
MAX_CARRIED_COMMITS = 100
LOCK_TRIES = 50  # x 0.1s waiting for another report of the same session
TICKET = re.compile(r"[A-Z][A-Z0-9]+-[0-9]+")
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


class Repo:
    def __init__(self):
        self.counts = Counter()
        self.files = set()

    def active(self):
        return any(self.counts.values())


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


def _git(cwd, *args):
    try:
        out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, errors="replace", timeout=3)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def make_repo_root(git=_git):
    """path -> its git toplevel ('' outside a repo), cached per directory."""
    cache = {}

    def root(path, cwd=None):
        if not path:
            return ""
        if not os.path.isabs(path):
            path = os.path.join(cwd or os.getcwd(), path)
        d = path if os.path.isdir(path) else os.path.dirname(path)
        while not os.path.isdir(d) and os.path.dirname(d) != d:
            d = os.path.dirname(d)  # a deleted file's folder may be gone too
        if d not in cache:
            cache[d] = git(d, "rev-parse", "--show-toplevel")
        return cache[d]

    return root


def make_find_commits(seen, git=_git):
    """(repo, start, end) -> (added, deleted) lines of each new commit made there in that time (epoch seconds), None if none was.
    Read from the repo's HEAD log, which keeps commits that were amended or rebased since.
    `seen` (shas) is updated in place, so a commit is counted once even across reports."""
    logs = {}

    def find_commits(repo, start, end):
        if repo not in logs:
            log = git(repo, "log", "-g", "-n", "100", "--no-show-signature", "--date=unix", "--format=%H %gd %gs", "HEAD")
            logs[repo] = re.findall(r"^(\w+) HEAD@\{(\d+)\} ?(.*)$", log, re.M)
        entries, found = logs[repo], None
        for i, (sha, when, action) in enumerate(entries):
            if not action.startswith("commit") or not start <= int(when) <= end:
                continue
            found = found or []
            if sha in seen:
                continue
            seen.append(sha)
            revs = ["--root", "--no-commit-id", sha]
            if action.startswith("commit (amend)") and i + 1 < len(entries):
                revs = [entries[i + 1][0], sha]  # an amend replaces the entry before it: only what it changed is new
            numstat = git(repo, "diff-tree", "-r", "-M", "--numstat", *revs)
            lines = re.findall(r"^(\d+)\t(\d+)\t", numstat, re.M)  # a binary file has "-" instead
            found.append((sum(int(a) for a, _ in lines), sum(int(d) for _, d in lines)))
        return found

    return find_commits


def _patch_lines(hunks):
    added = deleted = 0
    for h in hunks or []:
        for line in (h or {}).get("lines") or []:
            if line.startswith("+"):
                added += 1
            elif line.startswith("-"):
                deleted += 1
    return added, deleted


def _epoch(ts):
    """A transcript timestamp (UTC, "2026-12-07T10:00:30.123Z") in epoch seconds; 0 when there is none."""
    try:
        return calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return 0


def _ext(path):
    base = os.path.basename(path or "")
    return base.rsplit(".", 1)[-1].lower()[:10] if "." in base.lstrip(".") else "none"


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(x.get("text", "")) for x in content if isinstance(x, dict))
    return ""


def _is_prompt(r, content):
    """A typed user prompt: not a tool result, meta record, subagent, compact summary or local command."""
    if r.get("isMeta") or r.get("isSidechain") or r.get("isCompactSummary"):
        return False
    if isinstance(content, list) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content):
        return False
    text = _text(content).lstrip()
    return bool(text) and not text.startswith(("<", INTERRUPTED))


def collect(records, repo_root, calls=None, context=None, find_commits=lambda repo, start, end: None):
    """Parsed transcript records ->
    ({repo root: Repo}, session Counter, {model: token Counter}, session repo, its branch, session id).
    `calls` (tool_use id -> what its result needs) is updated in place, so a call whose result lands in a later
    report is still settled then. `context` (the main session's folder and branch) is carried the same way, so a
    window holding only background-subagent records still knows the session's repo."""
    repos = defaultdict(Repo)
    session = Counter()
    usage_by_msg = {}  # message id -> (model, usage); a streamed message repeats its usage, keep the last
    calls = {} if calls is None else calls
    context = {} if context is None else context
    last_ts, cwd = None, ""
    main_cwd, branch, session_id = context.get("cwd", ""), context.get("branch", ""), context.get("session_id", "")

    for r in records:
        if not isinstance(r, dict):
            continue
        cwd = r.get("cwd") or cwd  # per record, to resolve that record's relative paths
        if not r.get("isSidechain"):  # a subagent may work in another worktree and branch
            main_cwd = r.get("cwd") or main_cwd
            branch = r.get("gitBranch") or branch
            session_id = r.get("sessionId") or session_id
        ts = r.get("timestamp")
        # Subagents run inside the main session's time, so only main-session records count toward it.
        t = _epoch(ts)
        if t and not r.get("isSidechain"):
            if last_ts is not None and 0 < t - last_ts <= MAX_GAP_S:
                session["active_time_s"] += t - last_ts
            last_ts = t
        msg = r.get("message") if isinstance(r.get("message"), dict) else {}
        content = msg.get("content")

        if r.get("type") == "assistant":
            if msg.get("id") and isinstance(msg.get("usage"), dict):
                usage_by_msg[msg["id"]] = (msg.get("model") or "", msg["usage"])
            for x in content if isinstance(content, list) else []:
                if not isinstance(x, dict) or x.get("type") != "tool_use":
                    continue
                session["tool_calls"] += 1
                name = x.get("name")
                inp = x.get("input") if isinstance(x.get("input"), dict) else {}
                if name in SUBAGENT_TOOLS:
                    session["subagents"] += 1
                elif name == "Bash":
                    # Kiro's shell tool can name the folder to run in
                    folder = os.path.join(cwd, str(inp["cwd"])) if inp.get("cwd") else cwd
                    command = ShellCommand(str(inp.get("command") or ""), folder)
                    calls[x.get("id")] = {
                        "dir": command.commit_dir,
                        "pr_dir": command.pr_dir,
                        "tree": command.rewrites_tree,
                        "commit": command.commits,
                        "start": t,
                        "dirs": command.possible_commit_dirs if "commit" in command.code else [],
                    }
                elif name in EDIT_TOOLS:
                    repo = repo_root(inp.get("file_path") or inp.get("notebook_path"), cwd)
                    if repo:
                        calls[x.get("id")] = {"repo": repo}
            continue

        if r.get("type") != "user":
            continue
        steered = False  # the user stopped or turned down the agent in this record
        if _is_prompt(r, content):
            session["turns"] += 1
            context["steered"] = False
        elif not r.get("isSidechain") and _text(content).lstrip().startswith(INTERRUPTED):
            session["interrupts"] += 1
            steered = True
        settled = []  # (call, succeeded) for each tool result in this record
        for x in content if isinstance(content, list) else []:
            if not isinstance(x, dict) or x.get("type") != "tool_result":
                continue
            call = calls.pop(x.get("tool_use_id"), None) or {}
            settled.append((call, not x.get("is_error")))
            repo = call.get("repo", "")
            text = _text(x.get("content")) if x.get("is_error") else ""
            if HOOK_MESSAGE.match(text) or any(s in text for s in REJECTED):
                call["commit"] = False  # it never ran, so a commit made meanwhile is someone else's
            if any(s in text for s in REJECTED):
                session["tool_rejections"] += 1
                steered = True
            if not repo or HOOK_BLOCKED in text:
                continue
            repos[repo].counts["edits_proposed"] += 1
            if any(s in text for s in REJECTED):
                repos[repo].counts["edits_rejected"] += 1
        # A task counts as steered once, even when its interrupt lands in the next report.
        if steered and not context.get("steered"):
            session["turns_steered"] += 1
            context["steered"] = True

        res = r.get("toolUseResult") if isinstance(r.get("toolUseResult"), dict) else {}
        path = res.get("filePath")
        if path and ("structuredPatch" in res or res.get("type") == "create"):
            repo = repo_root(path, cwd)
            if repo:
                added, deleted = _patch_lines(res.get("structuredPatch"))
                if res.get("type") == "create" and not res.get("structuredPatch"):
                    text = res.get("content") or ""
                    added = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
                rp = repos[repo]
                rp.counts["ai_lines_added"] += added
                rp.counts["ai_lines_deleted"] += deleted
                rp.counts["edits_applied"] += 1
                rp.counts["edits_user_modified"] += bool(res.get("userModified"))
                rp.files.add(path)

        diff = res.get("bashEditDiff") if isinstance(res.get("bashEditDiff"), dict) else {}
        if any(c.get("tree") for c, _ in settled):
            diff = {}
        for f in diff.get("files") or []:
            fpath = (f or {}).get("filePath")
            repo = repo_root(fpath, cwd)
            if repo:
                added, deleted = _patch_lines(f.get("hunks"))
                rp = repos[repo]
                rp.counts["shell_lines_added"] += added
                rp.counts["shell_lines_deleted"] += deleted
                rp.files.add(fpath)

        git_op = res.get("gitOperation") if isinstance(res.get("gitOperation"), dict) else {}
        quiet_commit = any(c.get("commit") and ok for c, ok in settled)
        shell = next((c for c, _ in settled if "dir" in c), {"dir": cwd})
        op_dir = shell["dir"]
        # A command can fail after its commit (`git commit && make test`): git knows, so ask it then too
        if isinstance(git_op.get("commit"), dict) or any(c.get("commit") for c, _ in settled):
            repo = repo_root(op_dir, cwd) if (git_op or quiet_commit) and op_dir else ""
            roots = dict.fromkeys(repo_root(d, cwd) for d in shell.get("dirs") or []) if shell.get("start") else {}
            made = {root: find_commits(root, shell["start"], t) for root in roots if root}
            if repo and all(commits is None for commits in made.values()):
                made = {repo: [(0, 0)]}  # git can't confirm it: trust the command's text, without lines
            for root, commits in made.items():
                for added, deleted in commits or []:
                    repos[root].counts["commits"] += 1
                    repos[root].counts["committed_lines_added"] += added
                    repos[root].counts["committed_lines_deleted"] += deleted
        if isinstance(git_op.get("pr"), dict) and git_op["pr"].get("action") == "created":
            repo = repo_root(shell.get("pr_dir", op_dir), cwd)
            if repo:
                repos[repo].counts["prs"] += 1

    tokens = defaultdict(Counter)
    for model, u in usage_by_msg.values():
        for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            if isinstance(u.get(k), int):
                tokens[model or "unknown"][k] += u[k]
    context.update(cwd=main_cwd, branch=branch, session_id=session_id)
    session_repo = repo_root(main_cwd, main_cwd) if main_cwd else ""
    return repos, session, tokens, session_repo, branch, session_id


def remote_url(raw):
    """Normalized https remote ending in .git, without credentials; '' if unrecognized."""
    if raw.startswith(("https://", "http://")):
        url = raw
    elif raw.startswith("ssh://git@"):
        url = "https://" + raw[len("ssh://git@") :]
    elif raw.startswith("git@") and ":" in raw:
        url = "https://" + raw[len("git@") :].replace(":", "/", 1)
    else:
        return ""
    scheme, rest = url.split("://", 1)
    host, _, path = rest.partition("/")
    url = f"{scheme}://{host.rsplit('@', 1)[-1]}/{path}".rstrip("/")
    return url if url.endswith(".git") else url + ".git"


def _account_email():
    """The signed-in Claude Code account's email and its source."""
    if SOURCE == "kiro":
        return "", "none"
    path = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~"), ".claude.json")
    try:
        with open(path) as f:
            email = (json.load(f).get("oauthAccount") or {}).get("emailAddress") or ""
    except (OSError, ValueError, AttributeError):
        return "", "none"
    return (email, "claude_account") if "@" in email else ("", "none")


def _session_tags(session, tokens):
    keys = ("turns", "turns_steered", "interrupts", "tool_rejections", "tool_calls", "subagents", "active_time_s")
    tags = {k: str(session.get(k, 0)) for k in keys}
    if SOURCE == "kiro":  # Kiro sessions carry no token usage: leave the token tags out rather than report zero
        return tags
    total = Counter()
    for c in tokens.values():
        total.update(c)
    tags.update(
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
    plugin_version="",
    effort="",
    git=_git,
    now_ms=None,
):
    """One event per active repo. Session-wide counts and tokens go on one repo so they never double-count:
    the session folder's repo if it was active, else the busiest repo, else the session folder's repo."""
    urls = {}  # only repos with a remote can be joined to, so the primary is picked among those
    for r in {r for r, v in repos.items() if v.active()} | ({session_repo} if session_repo else set()):
        urls[r] = remote_url(git(r, "config", "--get", "remote.origin.url"))
    active = {r: v for r, v in repos.items() if v.active() and urls.get(r)}
    primary = session_repo if session_repo in active else ""
    if not primary and active:
        primary = max(active, key=lambda r: active[r].counts["ai_lines_added"] + active[r].counts["shell_lines_added"])
    # A window with no turn, tool call, edit or token used (e.g. a SessionEnd right after a Stop) sends nothing
    used = any(any(c.values()) for c in tokens.values())
    if not primary and urls.get(session_repo) and (used or session.get("turns") or session.get("tool_calls")):
        primary = session_repo
        active[primary] = Repo()

    now_ms = now_ms or int(time.time() * 1000)
    payloads = []
    for repo, rp in active.items():
        url = urls[repo]
        # On Kiro the signed-in account (passed in by the adapter) comes first: it's the org identity.
        email, id_src = os.environ.get("AGENTIC_ADVISOR_ACCOUNT_EMAIL") or "", "kiro_account"
        if SOURCE != "kiro" or "@" not in email:
            email, id_src = git(repo, "config", "user.email"), "git"
        if "@" not in email:
            email, id_src = _account_email()
        # The transcript records the session folder's branch; other repos need git.
        branch = session_branch if repo == session_repo else git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        branch = "" if branch == "HEAD" else branch
        ticket = TICKET.search(branch)
        tags = {k: str(rp.counts[k]) for k in COUNTS}
        lines = rp.counts["ai_lines_added"] + rp.counts["shell_lines_added"]  # also the event value
        tags["lines_added_total"] = str(lines)
        tags.update(
            files_touched=str(len(rp.files)),
            tool=SOURCE,
            repo=os.path.basename(url)[: -len(".git")],
            identity_source=id_src,
            event_uuid=str(uuid.uuid4()),
        )
        if rp.files:
            exts = Counter(_ext(f) for f in rp.files)
            tags["file_types"] = ",".join(f"{e}:{n}" for e, n in exts.most_common(10))
        # Other repos get zeros, so sums stay right and no session column is NULL.
        tags.update(_session_tags(session, tokens) if repo == primary else {k: "0" for k in _session_tags({}, {})})
        for k, v in (
            ("branch", branch),
            ("session_id", session_id),
            ("ticket", ticket.group(0) if ticket else ""),
            ("effort", effort),
            ("plugin_version", plugin_version),
        ):
            if v:
                tags[k] = v
        entity = {"repo_url": url}
        if email:
            entity["contributor_email"] = email
        payloads.append(
            {
                "metric_name": METRIC_NAME,
                "source": SOURCE,
                "timestamp": now_ms - len(payloads),  # events of one metric at the same time replace each other
                "value": lines,
                "entity": entity,
                "tags": tags,
            }
        )
    return payloads


def subagent_transcripts(transcript):
    d = os.path.join(os.path.splitext(transcript)[0], "subagents")
    try:
        return sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".jsonl"))
    except OSError:
        return []


def _collect_window(transcript, state_file):
    """Read the transcript lines since the last report, collect them, and save the new state."""
    try:
        with open(state_file) as f:
            state = json.load(f)
        offsets, calls = dict(state["offsets"]), dict(state["calls"])
        context = dict(state.get("context") or {})
    except (OSError, ValueError, KeyError, TypeError):
        offsets, calls, context = {}, {}, {}
    records = []
    for path in [transcript] + subagent_transcripts(transcript):
        lines, offsets[path] = read_new_lines(path, offsets.get(path, 0))
        for line in lines:
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    collected = collect(records, make_repo_root(), calls, context, make_find_commits(context.setdefault("commits", [])))
    # Save state before reporting: a lost POST drops one window, a resent one would double-count it.
    # Calls still waiting for a result carry over; interrupted ones never settle, so keep only the newest.
    # mkstemp: a fresh O_EXCL file, so a link planted at a predictable name is never followed.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(state_file) or ".", prefix=os.path.basename(state_file) + ".")
    context["commits"] = context["commits"][-MAX_CARRIED_COMMITS:]
    with os.fdopen(fd, "w") as f:
        json.dump({"offsets": offsets, "calls": dict(list(calls.items())[-MAX_CARRIED_CALLS:]), "context": context}, f)
    os.replace(tmp, state_file)
    return collected


def main(argv):
    transcript, state_file, plugin_version, effort = (list(argv[1:]) + ["", "", "", ""])[:4]
    if not transcript or not state_file:
        return
    # One report per session at a time: Stop and SessionEnd can overlap, and both would read the same offsets.
    with open(f"{state_file}.lock", "a") as lock:
        for _ in range(LOCK_TRIES):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(0.1)
        else:
            return  # the other report is still running and will cover this window
        collected = _collect_window(transcript, state_file)
    for payload in build_payloads(*collected, plugin_version, effort):
        print(json.dumps(payload))


if __name__ == "__main__":
    main(sys.argv)
