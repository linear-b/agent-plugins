"""Cases for the coding activity hook's modules. Run directly with python3 (see mini_pytest.py)."""

import json
import os
import pathlib
import subprocess
import sys
import time

import mini_pytest as pytest  # first: it puts the hooks on sys.path
import coding_activity as ca
import hooklib
from activity_turns import tool_name
from shell_command import ShellCommand
from transcript import epoch_ms

A, B = "/w/repo-a", "/w/repo-b"


def fake_root(path, cwd=None):
    path = path if (path or "").startswith("/") else f"{cwd}/{path}"
    return next((r for r in (A, B) if path == r or path.startswith(r + "/")), "")


def tool_use(id_, name, **inp):
    return {
        "type": "assistant",
        "cwd": A,
        "message": {"content": [{"type": "tool_use", "id": id_, "name": name, "input": inp}]},
    }


def tool_result(id_, result=None, error="", cwd=A):
    block = {"type": "tool_result", "tool_use_id": id_, "content": error or "ok"}
    if error:
        block["is_error"] = True
    rec = {"type": "user", "cwd": cwd, "message": {"content": [block]}}
    if result is not None:
        rec["toolUseResult"] = result
    return rec


def patch(*lines):
    return [{"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": list(lines)}]


def counts(records):
    repos, *_ = ca.collect(records, fake_root)
    return {r: dict(v.counts) for r, v in repos.items()}


def test_edits_count_added_and_deleted_lines_per_repo():
    records = [
        tool_use("e1", "Edit", file_path=f"{A}/x.py"),
        tool_result(
            "e1", {"filePath": f"{A}/x.py", "structuredPatch": patch(" a", "-b", "+c", "+d"), "userModified": True}
        ),
        tool_use("w1", "Write", file_path=f"{B}/new.md"),
        tool_result(
            "w1", {"type": "create", "filePath": f"{B}/new.md", "content": "one\ntwo\nthree", "structuredPatch": []}
        ),
    ]
    repos, *_ = ca.collect(records, fake_root)

    assert dict(repos[A].counts) == {
        "ai_lines_added": 2,
        "ai_lines_deleted": 1,
        "edits_applied": 1,
        "edits_user_modified": 1,
        "edits_proposed": 1,
    }
    assert repos[B].counts["ai_lines_added"] == 3
    assert repos[A].files == {f"{A}/x.py"} and repos[B].files == {f"{B}/new.md"}


def test_a_file_outside_any_repo_is_ignored():
    records = [
        tool_use("e1", "Edit", file_path="/tmp/scratch.py"),
        tool_result("e1", {"filePath": "/tmp/scratch.py", "structuredPatch": patch("+a")}),
    ]

    assert counts(records) == {}


def test_a_rejected_edit_counts_but_a_hook_blocked_one_does_not():
    records = [
        tool_use("e1", "Edit", file_path=f"{A}/x.py"),
        tool_result("e1", error="User rejected tool use"),
        tool_use("e2", "Write", file_path=f"{A}/y.py"),
        tool_result("e2", error="PreToolUse:Write hook error: run the skill first"),
    ]

    assert counts(records)[A] == {"edits_proposed": 1, "edits_rejected": 1}


def test_shell_edits_count_but_a_checkout_does_not():
    diff = {"files": [{"filePath": f"{A}/x.py", "hunks": patch("+a", "+b", "-c")}]}
    records = [
        tool_use("b1", "Bash", command="sed -i 's/a/b/' x.py"),
        tool_result("b1", {"bashEditDiff": diff}),
        tool_use("b2", "Bash", command="cd /w/repo-a && git checkout -b feature origin/develop"),
        tool_result("b2", {"bashEditDiff": diff}),
    ]

    assert counts(records)[A] == {"shell_lines_added": 2, "shell_lines_deleted": 1}


def test_commits_and_created_prs():
    records = [
        tool_use("b1", "Bash", command="git commit -m x"),
        tool_result("b1", {"gitOperation": {"commit": {"sha": "abc", "kind": "committed"}}}),
        tool_use("b2", "Bash", command="cd /w/repo-b && git add . && git commit -q -m y"),  # quiet: no gitOperation
        tool_result("b2", {"stdout": ""}),
        tool_use("b3", "Bash", command="git commit -m nothing"),
        tool_result("b3", error="nothing to commit"),
        tool_use("b4", "Bash", command="python3 -c \"print('git commit' in s)\""),
        tool_result("b4", {"stdout": "False"}),
        tool_use("b5", "Bash", command="gh pr create --title t"),
        tool_result("b5", {"gitOperation": {"pr": {"number": 7, "action": "created"}}}),
        tool_use("b6", "Bash", command="gh pr view 7"),
        tool_result("b6", {"gitOperation": {"pr": {"number": 7, "action": "viewed"}}}),
    ]

    found = {r: {k: n for k, n in c.items() if n} for r, c in counts(records).items()}
    assert found == {A: {"commits": 1, "prs": 1}, B: {"commits": 1}}


def test_a_failed_commit_in_a_command_that_also_pushed_is_not_a_commit():
    records = [
        tool_use("b1", "Bash", command="git push; git commit -m x"),
        tool_result("b1", {"gitOperation": {"push": {"branch": "main"}}}, error="nothing to commit"),
    ]

    assert not any(c["commits"] for c in counts(records).values())


@pytest.mark.parametrize(
    "command, folder",
    [
        ("git commit -m x", A),
        ("cd /w/repo-b && git commit -m x", B),
        ("set -e\ncd /w/repo-b\ngit commit -m x", B),
        ("make lint; cd '/w/repo-b'; git commit -m x", B),
        ("cd /w/repo-a && make && cd /w/repo-b && git commit -m x", B),
        ("cd /w/repo-b && git commit -m x && cd /w/repo-a", B),
        ("cd /w && cd repo-b && git commit -m x", "/w/repo-b"),
        ("git -C /w/repo-b add . && git -C /w/repo-b commit -m x", B),
        ("git -C /w/repo-b log -1; git commit -m x", A),
        ("git -C /w/repo-b push && gh pr create --fill", A),
        ("git -C /w/repo-b push && gh pr create --fill -R org/repo-b", B),
        ("(cd /w/repo-b && ls); git commit -m x", A),
        ("(cd /w/repo-b && git commit -m x)", B),
        ("cd /w/repo-b && ls && cd - && git commit -m x", ""),
        ("pushd /w/repo-b && git commit -m x", B),
        ("{ cd /w/repo-b; git commit -m x; }", B),
        ("cd `mktemp -d` && git commit -m x", ""),
        ('cd "$PWD" && git commit -m x', A),
        ('cd /w && cd "$PWD/repo-b" && git commit -m x', B),
        ("git -c core.hooksPath=/dev/null -C /w/repo-b commit -m x", B),
        ("cd /w/repo-b && GIT_EDITOR=true git commit --amend && cd /w/repo-a", B),
        ("cd /w/repo-b\ngh pr create --fill", B),
        ('R=/w; W="$R/repo-b"\ncd "$W" && git commit -m x', B),
        ('W=/w; git -C "$W"/repo-b commit -m x', B),
        ('git -C "/w/repo b" commit -m x', "/w/repo b"),
        ('cd "$UNSET_IN_TEST" && git commit -m x', ""),
        ("cd ${HOME:-/w} && git commit -m x", ""),
        ("W=$(mktemp -d); cd $W && git commit -m x", ""),
        ("cd /w/my\\ repo && git commit -m x", "/w/my repo"),
        ('cd "$(git rev-parse --show-toplevel)" && gh pr create --fill', A),
        ("cd /w/repo-a && GH_TOKEN=x gh pr create --fill && cd /w/repo-b", A),
        ("printf 'example; cd /w/repo-b;'; gh pr create --fill", A),
        ('git commit -m "say \\"hi\\"; cd /w/repo-b" && gh pr create --fill', A),
        ("pushd /w/repo-b; popd; gh pr create --fill", ""),
        ("pushd /x; popd; cd /w/repo-b && gh pr create --fill", B),
        ("cd $(mktemp -d) && cd sub && git commit -m x", ""),
        ("# don't push yet\ncd /w/repo-b && echo 'x' && git commit -qm x", B),
        ("cd /w/repo-b # don't; cd /x\ngh pr create --title 'x'", B),
        ("git --git-dir=/w/repo-b/.git --work-tree=/w/repo-b commit -qm x", ""),
        ("git --git-dir /w/repo-b/.git commit -qm x", ""),
        ("git -C /w/my\\ repo commit -qm x", "/w/my repo"),
        ("(cd /w/repo-b && (true) && ls); gh pr create --fill", A),
    ],
)
def test_the_folder_a_command_commits_in(command, folder):
    shell = ShellCommand(command, A)

    assert (shell.commit_dir if shell.commits else shell.pr_dir) == folder


def test_git_options_and_env_vars_do_not_hide_a_tree_command():
    for cmd in ("git --no-pager stash pop", "git -c core.pager=cat -C x stash pop", "GIT_PAGER=cat git stash pop",
                "git --git-dir /x stash pop", 'GIT_SEQUENCE_EDITOR="sed -i x" git rebase -i'):  # fmt: skip
        assert ShellCommand(cmd).rewrites_tree, cmd
    for cmd in ("git --no-pager diff", "git log --grep checkout", "echo git stash pop"):
        assert not ShellCommand(cmd).rewrites_tree, cmd
    assert ShellCommand('git -c user.name="A B" commit -m x').commits


def test_the_command_folder_is_found_behind_options_and_in_quotes():
    for cmd in (
        "git --no-pager -C /w/repo-b commit -qm x",
        "git -c a.b=c -C '/w/repo-b' commit -qm x",
        'cd "/w/repo-b" && git commit',
    ):
        assert ShellCommand(cmd, A).commit_dir == B, cmd
    assert ShellCommand("cd '/w/my repo' && ls", A).commit_dir == "/w/my repo"
    assert ShellCommand("git commit -C HEAD", A).commit_dir == A


def test_many_git_options_do_not_slow_the_match():
    start = time.monotonic()
    for option in ("--ab ", "-C ", "-c -C ", "--ab=x ", "--git-dir ", "-C $(x ", "-c 'a' ", '-c "a ', "-c a=$x"):
        shell = ShellCommand("git " + option * 200 + "x", A)
        assert not shell.rewrites_tree and shell.commit_dir and shell.pr_dir
    for part in ("(", "cd ", "cd x;", "A=$A;", "'", "$(", "(cd x) ", "\n", "A=b\n", "# '", "a\\ "):
        shell = ShellCommand(part * 2000 + "git commit", A)
        assert shell.commit_dir is not None and shell.pr_dir is not None
        shell.possible_commit_dirs
    assert ShellCommand("(" * 2000 + "cd x" + ")" * 2000 + "; git commit", A).commit_dir == A
    assert time.monotonic() - start < 5  # runaway matching takes minutes; CI machines are slow


def test_folders_that_do_not_exist_do_not_crowd_out_real_ones(tmp_path):
    names = [f"r{i}" for i in range(8)]
    for name in names:
        (tmp_path / name).mkdir()
    command = "; ".join(f"(cd {name} && git commit -qm x)" for name in names)

    assert {str(tmp_path / name) for name in names} <= set(ShellCommand(command, str(tmp_path)).possible_commit_dirs)


def test_a_commit_in_an_unknown_folder_is_not_credited_to_the_session_repo():
    records = [
        tool_use("b1", "Bash", command='cd "$UNSET_IN_TEST" && git commit -q -m x'),
        tool_result("b1", {"stdout": ""}),
    ]

    assert counts(records) == {}


def _repo(path):
    def git(*args, at=0):
        env = {**os.environ, "GIT_COMMITTER_DATE": f"@{at} +0000", "GIT_CONFIG_GLOBAL": os.devnull}
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "-C", str(path), *who, *args], check=True, capture_output=True, env=env)

    path.mkdir()
    git("init", "-q", "-b", "main")
    return git


def test_commit_lines_count_each_commit_in_the_window_once(tmp_path):
    repo = tmp_path / "repo"
    git = _repo(repo)
    (repo / "f.txt").write_text("1\n2\n3\n")
    git("add", ".")
    git("commit", "-m", "first", at=1000)
    (repo / "f.txt").write_text("1\n2\nthree\nfour\n")
    (repo / "logo.png").write_bytes(b"\0\1")
    git("add", ".")
    git("commit", "-m", "second", at=2000)
    (repo / "f.txt").write_text("1\n2\nthree\nfour\nfive\n")
    git("commit", "-a", "--amend", "-m", "second", at=3000)
    git("mv", "f.txt", "g.txt")
    git("commit", "-m", "rename", at=4000)
    seen = []
    find = ca.make_find_commits(seen)

    assert find(str(repo), 1000, 1000) == [(3, 0)]  # the first commit has no parent
    assert find(str(repo), 2000, 2001) == [(2, 1)]  # amended later, still in the HEAD log
    assert find(str(repo), 3000, 3001) == [(1, 0)]  # the amend adds only what it changed
    assert find(str(repo), 4000, 4001) == [(0, 0)]
    assert ca.make_find_commits(seen)(str(repo), 1000, 4001) == []  # all counted in an earlier report
    assert find(str(tmp_path / "gone"), 1000, 4001) is None


def test_commits_the_agent_did_not_write_add_no_lines(tmp_path):
    repo = tmp_path / "repo"
    git = _repo(repo)
    (repo / "f.txt").write_text("1\n")
    git("add", ".")
    git("commit", "-m", "base", at=1000)
    git("checkout", "-q", "-b", "other")
    (repo / "theirs.txt").write_text("1\n2\n3\n")
    git("add", ".")
    git("commit", "-m", "theirs", at=2000)
    git("checkout", "-q", "main", at=3000)
    git("merge", "--no-ff", "other", at=3000)

    assert ca.make_find_commits([])(str(repo), 3000, 3001) is None


REJECT = "The user doesn't want to proceed with this tool use. The tool use was rejected."


def _commit_calls(tmp_path, commands, committed, error=""):
    """{repo: (commits, lines added)} for commands run at the same time, where the `committed` repos got a commit then."""
    a, b = tmp_path / "a", tmp_path / "b"
    for path, text in ((a, "1\n"), (b, "1\n2\n")):
        git = _repo(path)
        (path / "f.txt").write_text(text)
        git("add", ".")
        at = 1796601602 if path.name in committed else 1000  # 2026-12-07T00:00:02Z
        git("-c", "i18n.commitEncoding=latin1", "commit", "-m", b"caf\xe9", at=at)  # not UTF-8
    records = []
    for i, command in enumerate(commands):
        call, result = (
            tool_use(f"b{i}", "Bash", command=command.format(b=b)),
            tool_result(f"b{i}", {"stdout": ""}, error),
        )
        call.update(cwd=str(a), timestamp="2026-12-07T00:00:00.500Z")
        result.update(cwd=str(a), timestamp="2026-12-07T00:00:05.000Z")
        records += [call, result]
    repos, *_ = ca.collect(records, ca.make_repo_root(), find_commits=ca.make_find_commits([]))
    return {os.path.basename(r): (v.counts["commits"], v.counts["committed_lines_added"]) for r, v in repos.items()}


@pytest.mark.parametrize(
    "command, expected",
    [
        ("(cd {b} && ls); git commit -qm x", {"a": (1, 1)}),
        ("cd {b} && ls && cd - && git commit -qm x", {"a": (1, 1)}),
        ("if true; then cd {b}; fi; git commit -qm x", {"b": (1, 2)}),
        ("cd {b}/.. && git -C b commit -qm x && cd /", {"b": (1, 2)}),
        ("cd {b} && git commit -qm x && cd ../a && git commit -qm x", {"a": (1, 1), "b": (1, 2)}),
        ("cd {b}/..; (cd a && git commit -qm x); (cd b && git commit -qm x)", {"a": (1, 1), "b": (1, 2)}),
        ("cd {b}/tmp && git commit -qm x && rm -r {b}/tmp", {"b": (1, 2)}),
    ],
)
def test_git_decides_which_repo_got_the_commit(tmp_path, command, expected):
    assert _commit_calls(tmp_path, [command], expected) == expected


@pytest.mark.parametrize("error", [REJECT, "PreToolUse:Bash hook error: not now"])
def test_a_commit_made_while_a_call_was_turned_down_is_not_the_agents(tmp_path, error):
    assert _commit_calls(tmp_path, ["git commit -qm x"], "a", error=error) == {}


def test_a_commit_counts_even_when_the_command_fails_after_it(tmp_path):
    error = "Exit code 1: expected a hook error"  # the command's own output, not a hook's message
    assert _commit_calls(tmp_path, ["git commit -qm x && make test"], "a", error=error) == {"a": (1, 1)}


def test_commits_of_parallel_calls_count_once_each(tmp_path):
    commands = ["cd {b} && git commit -qm x", "git commit -qm x"]  # the first one's folders include the second's

    assert _commit_calls(tmp_path, commands, "ab") == {"a": (1, 1), "b": (1, 2)}


def test_a_merge_adds_no_lines(tmp_path):
    repo = tmp_path / "repo"
    git = _repo(repo)
    (repo / "f.txt").write_text("1\n")
    git("add", ".")
    git("commit", "-m", "base", at=1000)
    git("checkout", "-q", "-b", "other")
    (repo / "theirs.txt").write_text("1\n2\n3\n")
    git("add", ".")
    git("commit", "-m", "theirs", at=2000)
    git("checkout", "-q", "main", at=3000)
    git("merge", "--no-ff", "other", at=3000)
    git("reset", "-q", "--hard", "HEAD^", at=3500)
    git("merge", "--no-ff", "--no-commit", "other", at=4000)
    git("commit", "-m", "merge by hand", at=4000)

    assert ca.make_find_commits([])(str(repo), 3000, 3001) is None
    assert ca.make_find_commits([])(str(repo), 4000, 4001) == [(0, 0)]


def test_lines_written_by_a_script_in_another_worktree_are_reported_from_its_commit(tmp_path):
    session, other = tmp_path / "session", tmp_path / "other"
    _repo(session)("remote", "add", "origin", "git@github.com:org/session.git")
    git = _repo(other)
    git("remote", "add", "origin", "git@github.com:org/other.git")
    (other / "f.txt").write_text("1\n2\n")
    git("add", ".")
    git("commit", "-m", "x", at=1796601602)
    call = tool_use("b1", "Bash", command=f"set -e\ncd {other}\npython3 edit.py\ngit commit -qam x")
    result = tool_result("b1", {"stdout": ""}, cwd=str(session))
    call.update(cwd=str(session), timestamp="2026-12-07T00:00:00.500Z")
    result.update(timestamp="2026-12-07T00:00:05.000Z")
    transcript = tmp_path / "s.jsonl"
    transcript.write_text("".join(json.dumps(r) + "\n" for r in (call, result)))

    sent = [payload for _, payload in ca.report(str(transcript), str(tmp_path / "s.activity"), "high")]

    (event,) = [p for p in sent if p["metric_name"] == ca.Metric.ACTIVITY]
    tags = event["tags"]
    assert (tags["repo"], tags["commits"], tags["committed_lines_added"], tags["committed_lines_deleted"]) == (
        "other",
        "1",
        "2",
        "0",
    )
    assert event["value"] == 0  # kept apart from the lines the agent was seen writing


def test_events_of_one_metric_never_share_a_time():
    events = [{"metric_name": m, "timestamp": t} for m, t in (("a", 5), ("a", 5), ("a", 4), ("b", 5))]

    spread = ca.events.spread(events)
    assert [(p["metric_name"], p["timestamp"]) for p in spread] == [("a", 5), ("a", 4), ("a", 3), ("b", 5)]


def test_a_pr_goes_to_the_folder_it_was_opened_from():
    command = "cd /w/repo-a && git commit -qm x && cd /w/repo-b && gh pr create --fill"
    records = [
        tool_use("b1", "Bash", command=command),
        tool_result("b1", {"gitOperation": {"pr": {"number": 7, "action": "created"}}}),
    ]

    found = counts(records)
    assert (found[A]["commits"], found[B]) == (1, {"prs": 1})


def test_parallel_calls_count_each_commit_once(tmp_path):
    git = _repo(tmp_path / "repo")
    for at in (1796601601, 1796601602):
        git("commit", "--allow-empty", "-m", "x", at=at)
    records = [tool_use(i, "Bash", command="git commit -qm x") for i in ("b1", "b2")]
    records += [tool_result(i, {"stdout": ""}) for i in ("b1", "b2")]
    for i, r in enumerate(records):
        r.update(cwd=str(tmp_path / "repo"), timestamp=f"2026-12-07T00:00:0{0 if i < 2 else 3}.000Z")

    repos, *_ = ca.collect(records, ca.make_repo_root(), find_commits=ca.make_find_commits([]))

    assert [r.counts["commits"] for r in repos.values()] == [2]


def test_git_commands_inside_a_heredoc_are_text_not_commands():
    diff = {"files": [{"filePath": f"{A}/README.md", "hunks": patch("+a", "+b")}]}
    for delim in ("'EOF'", "'DOC-END'", "DOC.END"):
        end = delim.strip("'")
        command = f"cat > README.md <<{delim}\ngit checkout feature\ngit commit -m example\n{end}"
        records = [tool_use("b1", "Bash", command=command), tool_result("b1", {"bashEditDiff": diff})]

        assert counts(records)[A] == {"shell_lines_added": 2, "shell_lines_deleted": 0}, delim


def test_a_subagent_in_another_repo_does_not_move_the_session():
    records = [
        {"type": "user", "cwd": A, "gitBranch": "main-branch", "message": {"content": "go"}},
        {"type": "user", "cwd": B, "gitBranch": "sub-branch", "isSidechain": True, "message": {"content": "x"}},
    ]
    *_, session_repo, branch, _ = ca.collect(records, fake_root)

    assert (session_repo, branch) == (A, "main-branch")


def test_tokens_dedup_by_message_and_session_counts():
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}
    msg = {"id": "m1", "model": "claude-x", "usage": usage, "content": []}
    records = [
        {"type": "user", "cwd": A, "timestamp": "2026-12-07T10:00:00Z", "message": {"content": "fix the bug"}},
        {"type": "user", "cwd": A, "isMeta": True, "message": {"content": "meta"}},
        {"type": "user", "cwd": A, "message": {"content": "<local-command-stdout>x</local-command-stdout>"}},
        {"type": "assistant", "timestamp": "2026-12-07T10:00:30Z", "message": msg},
        {"type": "assistant", "timestamp": "2026-12-07T10:20:00Z", "message": msg},  # streamed repeat, idle gap
        tool_use("t1", "Task", prompt="explore"),
    ]
    _, session, tokens, session_repo, *_ = ca.collect(records, fake_root)

    assert session_repo == A
    assert (session["turns"], session["tool_calls"], session["subagents"], session["active_time_s"]) == (1, 1, 1, 30)
    assert dict(tokens) == {"claude-x": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}}


def test_active_time_ignores_subagent_records_and_local_timezone(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    # Read as New York local time, 01:59 -> 02:01 on the night clocks go back would not be 2 minutes.
    records = [
        {"type": "user", "timestamp": "2026-11-01T01:59:00Z"},
        {"type": "assistant", "timestamp": "2026-11-01T02:01:00Z", "message": {}},
        # The subagent's file is read after the main one, over the same 2 minutes.
        {"type": "user", "timestamp": "2026-11-01T02:00:00Z", "isSidechain": True},
        {"type": "user", "timestamp": "2026-11-01T02:00:50Z", "isSidechain": True},
    ]
    try:
        _, session, *_ = ca.collect(records, fake_root)
    finally:
        monkeypatch.undo()
        time.tzset()

    assert session["active_time_s"] == 120


def fake_git(cwd, *args):
    return {
        ("config", "--get", "remote.origin.url"): f"git@github.com:org/{cwd.rsplit('/', 1)[-1]}.git",
        ("config", "user.email"): "dev@example.com",
        ("rev-parse", "--abbrev-ref", "HEAD"): "ABC-12-thing",
    }.get(args, "")


def test_payloads_put_session_counts_and_tokens_on_one_repo_only():
    records = [
        {"type": "user", "cwd": B, "gitBranch": "XYZ-9-from-transcript", "message": {"content": "go"}},
        {
            "type": "assistant",
            "cwd": B,
            "message": {"id": "m1", "model": "claude-x", "usage": {"output_tokens": 7}, "content": []},
        },
        tool_result("e1", {"filePath": f"{A}/x.py", "structuredPatch": patch("+a")}, cwd=B),
        tool_result("e2", {"filePath": f"{B}/y.ts", "structuredPatch": patch("+a", "+b")}, cwd=B),
    ]
    payloads = ca.build_payloads(*ca.collect(records, fake_root), "high", git=fake_git, now_ms=1)
    by_repo = {p["tags"]["repo"]: p for p in payloads}

    assert set(by_repo) == {"repo-a", "repo-b"}
    # The session folder's branch comes from the transcript; the other repo's from git.
    assert (
        by_repo["repo-b"]["tags"]["branch"] == "XYZ-9-from-transcript"
        and by_repo["repo-b"]["tags"]["ticket"] == "XYZ-9"
    )
    assert by_repo["repo-b"]["tags"]["tokens_output"] == "7" and by_repo["repo-b"]["tags"]["turns"] == "1"
    # Session counts stay on one repo; the other gets zeros, so sums are right and nothing is NULL.
    assert by_repo["repo-a"]["tags"]["tokens_output"] == "0" and by_repo["repo-a"]["tags"]["turns"] == "0"
    assert "model" not in by_repo["repo-a"]["tags"]
    a = by_repo["repo-a"]
    assert all(a["tags"][k] == "0" for k in ("shell_lines_added", "edits_proposed", "commits", "prs"))
    assert a["metric_name"] == "agentic_advisor.coding_activity" and a["value"] == 1 and a["timestamp"] == 1
    assert a["entity"] == {"repo_url": "https://github.com/org/repo-a.git", "contributor_email": "dev@example.com"}
    assert {
        k: a["tags"][k] for k in ("branch", "ticket", "effort", "plugin_version", "files_touched", "file_types")
    } == {
        "branch": "ABC-12-thing",
        "ticket": "ABC-12",
        "effort": "high",
        "plugin_version": hooklib.version(),
        "files_touched": "1",
        "file_types": "py:1",
    }
    assert all(isinstance(v, str) for p in payloads for v in p["tags"].values())


def test_session_counts_go_to_a_repo_that_is_reported():
    records = [
        {"type": "user", "cwd": B, "message": {"content": "go"}},  # session folder repo-b has no remote
        tool_result("e1", {"filePath": f"{A}/x.py", "structuredPatch": patch("+a")}, cwd=B),
        tool_result("e2", {"filePath": f"{B}/y.py", "structuredPatch": patch("+a")}, cwd=B),
    ]
    no_remote_b = lambda cwd, *args: "" if cwd == B else fake_git(cwd, *args)  # noqa: E731
    payloads = ca.build_payloads(*ca.collect(records, fake_root), git=no_remote_b)

    assert [(p["tags"]["repo"], p["tags"]["turns"]) for p in payloads] == [("repo-a", "1")]


def test_file_types_count_each_file_once():
    edit = tool_result("e1", {"filePath": f"{A}/x.py", "structuredPatch": patch("+a")})
    payloads = ca.build_payloads(*ca.collect([edit, edit, edit], fake_root), git=fake_git)

    assert (payloads[0]["tags"]["file_types"], payloads[0]["tags"]["files_touched"]) == ("py:1", "1")


def test_a_call_whose_result_lands_in_the_next_report_is_still_settled():
    diff = {"files": [{"filePath": f"{A}/x.py", "hunks": patch("+a")}]}
    calls = {}
    ca.collect(
        [tool_use("b1", "Bash", command="git stash pop"), tool_use("e1", "Edit", file_path=f"{A}/y.py")],
        fake_root,
        calls,
    )
    repos, *_ = ca.collect(
        [tool_result("b1", {"bashEditDiff": diff}), tool_result("e1", error="User rejected tool use")], fake_root, calls
    )

    assert dict(repos[A].counts) == {"edits_proposed": 1, "edits_rejected": 1} and calls == {}


def test_a_turn_with_no_edits_still_reports_its_tokens_on_the_session_repo():
    records = [{"type": "assistant", "cwd": A, "message": {"id": "m1", "model": "m", "usage": {"output_tokens": 3}}}]
    payloads = ca.build_payloads(*ca.collect(records, fake_root), git=fake_git)

    assert len(payloads) == 1 and payloads[0]["value"] == 0 and payloads[0]["tags"]["tokens_output"] == "3"


@pytest.mark.parametrize(
    "raw, url",
    [
        ("git@github.com:org/r.git", "https://github.com/org/r.git"),
        ("ssh://git@github.com/org/r", "https://github.com/org/r.git"),
        ("https://user:tok@github.com/org/r/", "https://github.com/org/r.git"),
        ("/local/path", ""),
    ],
)
def test_remote_url_is_normalized_without_credentials(raw, url):
    assert hooklib.remote_url(raw) == url


def test_a_half_written_last_line_waits(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_bytes(b'{"a": 1}\n{"b"')

    lines, offset = ca.read_new_lines(str(f), 0)

    assert lines == ['{"a": 1}'] and offset == 9


def test_a_line_separator_inside_a_json_string_does_not_split_the_record(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text(json.dumps({"a": "x\u2028y"}, ensure_ascii=False) + "\n", encoding="utf-8")

    lines, _ = ca.read_new_lines(str(f), 0)

    assert [json.loads(line) for line in lines] == [{"a": "x\u2028y"}]


def test_a_window_with_only_subagent_records_keeps_the_session_repo():
    context = {}
    ca.collect([{"type": "user", "cwd": A, "gitBranch": "b1", "message": {"content": "go"}}], fake_root, {}, context)
    usage = {"id": "m1", "model": "m", "usage": {"output_tokens": 4}}
    later = [{"type": "assistant", "cwd": B, "isSidechain": True, "message": usage}]
    *_, tokens, session_repo, branch, _ = ca.collect(later, fake_root, {}, context)

    assert (session_repo, branch, tokens["m"]["output_tokens"]) == (A, "b1", 4)


def test_a_report_waits_for_another_report_of_the_same_session(tmp_path):
    import fcntl

    transcript, state = tmp_path / "s.jsonl", tmp_path / "s.activity"
    transcript.write_text(json.dumps({"type": "user", "cwd": A, "message": {"content": "go"}}) + "\n")
    saved = ca.LOCK_TRIES
    ca.LOCK_TRIES = 2
    try:
        with open(f"{state}.lock", "a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            assert ca.report(str(transcript), str(state), "") == []
    finally:
        ca.LOCK_TRIES = saved

    assert not state.exists()  # nothing read, so the next report still has it


def prompt(text, **extra):
    return {"type": "user", "cwd": A, "sessionId": "s-1", "message": {"content": text}, **extra}


INTERRUPT = {
    "type": "user",
    "cwd": A,
    "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]},
}


def test_interrupts_and_rejections_mark_a_task_steered_once():
    records = [
        prompt("add the endpoint"),
        tool_use("e1", "Edit", file_path=f"{A}/x.py"),
        tool_result("e1", error=REJECT),
        tool_use("b1", "Bash", command="make test"),
        tool_result("b1", error=REJECT),
        INTERRUPT,
        prompt("use the existing helper instead"),
        prompt("now the docs"),
        {**INTERRUPT, "isSidechain": True},  # a subagent's copy of the stop is not a second interrupt
    ]
    repos, session, *_, session_id = ca.collect(records, fake_root)

    assert {k: session[k] for k in ("turns", "turns_steered", "interrupts", "tool_rejections")} == {
        "turns": 3,
        "turns_steered": 1,
        "interrupts": 1,
        "tool_rejections": 2,
    }
    assert repos[A].counts["edits_rejected"] == 1 and session_id == "s-1"


def test_a_steer_that_lands_in_the_next_report_still_counts_once():
    context = {}
    ca.collect([prompt("go")], fake_root, {}, context)
    _, first, *_ = ca.collect([INTERRUPT], fake_root, {}, context)
    _, second, *_ = ca.collect(
        [tool_use("b1", "Bash", command="ls"), tool_result("b1", error=REJECT)], fake_root, {}, context
    )

    assert (first["turns_steered"], second["turns_steered"], second["tool_rejections"]) == (1, 0, 1)


def test_efficiency_counts_and_session_id_ride_on_the_primary_event_only():
    records = [
        prompt("go"),
        INTERRUPT,
        tool_result("e1", {"filePath": f"{A}/x.py", "structuredPatch": patch("+a")}),
        tool_result("e2", {"filePath": f"{B}/y.py", "structuredPatch": patch("+a")}),
    ]
    by_repo = {p["tags"]["repo"]: p["tags"] for p in ca.build_payloads(*ca.collect(records, fake_root), git=fake_git)}
    keys = ("turns", "turns_steered", "interrupts", "tool_rejections")

    assert [by_repo["repo-a"][k] for k in keys] == ["1", "1", "1", "0"]
    assert [by_repo["repo-b"][k] for k in keys] == ["0", "0", "0", "0"]
    assert by_repo["repo-a"]["session_id"] == by_repo["repo-b"]["session_id"] == "s-1"


def test_a_link_planted_at_the_old_temp_name_is_not_followed(tmp_path):
    transcript, state = tmp_path / "s.jsonl", tmp_path / "s.activity"
    transcript.write_text(json.dumps({"type": "user", "cwd": A, "message": {"content": "go"}}) + "\n")
    victim = tmp_path / "victim"
    victim.write_text("keep")
    pathlib.Path(f"{state}.{os.getpid()}").symlink_to(victim)

    ca._collect_window(str(transcript), str(state))

    assert victim.read_text() == "keep" and json.loads(state.read_text())["offsets"]


def test_each_window_is_reported_once(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:org/demo.git"], check=True)
    transcript, state = tmp_path / "s.jsonl", tmp_path / "s.activity"
    rec = tool_result(
        "w1",
        {"type": "create", "filePath": str(repo / "a.py"), "content": "x\ny\n", "structuredPatch": []},
        cwd=str(repo),
    )
    transcript.write_text(json.dumps(rec) + "\n")

    first = [payload for _, payload in ca.report(str(transcript), str(state), "")]
    again = ca.report(str(transcript), str(state), "")

    assert [(p["tags"]["repo"], p["value"]) for p in first] == [("demo", 2)]
    assert first[0]["tags"]["lines_added_total"] == "2"
    assert again == []


def edits(*names):
    return [tool_result(f"e{i}", {"filePath": f"{A}/{n}", "structuredPatch": patch("+a")}) for i, n in enumerate(names)]





def test_the_turn_continues_across_reports_and_from_a_state_without_it(tmp_path):
    transcript, state = tmp_path / "t.jsonl", tmp_path / "s.activity"
    transcript.write_text("".join(json.dumps(prompt(t)) + "\n" for t in ("one", "two")))
    assert ca._collect_window(str(transcript), str(state))[1]["turn"] == 2
    old = json.loads(state.read_text())
    del old["context"]["turn"]  # saved by a version that didn't count turns
    state.write_text(json.dumps(old))
    with transcript.open("a") as f:
        f.write(json.dumps(prompt("three")) + "\n")
    assert ca._collect_window(str(transcript), str(state))[1]["turn"] == 3


def test_a_transcript_rebuilt_with_other_bytes_still_counts_the_next_prompt(tmp_path):
    # Kiro's copy is rebuilt when a session resumes, and needn't match the old bytes up to the saved offset.
    transcript, state = tmp_path / "t.jsonl", tmp_path / "s.activity"
    one = prompt("one", timestamp="2026-12-20T10:00:00.000Z")
    transcript.write_text(json.dumps(one) + "\n" + json.dumps({"type": "system", "pad": "x" * 200}) + "\n")
    assert ca._collect_window(str(transcript), str(state))[1]["turn"] == 1
    two = prompt("two", timestamp="2026-12-20T10:05:00.000Z")
    transcript.write_text(json.dumps(one) + "\n" + json.dumps(two) + "\n")

    _, context, turns = ca._collect_window(str(transcript), str(state))

    assert context["turn"] == 2 and turns[2].counts["prompts"] == 1 and 1 not in turns


def test_epoch_ms_keeps_milliseconds_and_survives_bad_values():
    assert epoch_ms("2026-12-07T10:00:00.250Z") == 1796637600250
    assert epoch_ms("2026-12-07T10:00:00Z") == 1796637600000
    assert [epoch_ms(x) for x in (None, "", "soon", 5)] == [0, 0, 0, 0]


def at(second, record, **extra):
    return {**record, "timestamp": f"2026-12-07T10:{second // 60:02}:{second % 60:02}.000Z", **extra}


def reply(id_="m1", model="claude-x", **usage):
    return {"type": "assistant", "cwd": A, "message": {"id": id_, "model": model, "usage": usage, "content": []}}


def test_each_turn_gets_its_own_time_tokens_and_tools():
    records = [
        at(0, prompt("one")),
        at(10, tool_use("a", "Bash", command="ls")),
        at(12, tool_result("a", error="Exit code 1")),
        at(20, {"type": "user", "cwd": A, "message": {"content": "[Request interrupted by user]"}}),
        at(60, prompt("two")),
        at(70, reply("m1", input_tokens=10, cache_read_input_tokens=90, output_tokens=5)),
        at(71, reply("m1", input_tokens=10, cache_read_input_tokens=90, output_tokens=7)),  # the same message, streamed
        at(72, {"type": "system", "subtype": "compact_boundary"}),
        at(80, reply("m2", input_tokens=20, output_tokens=1)),
    ]
    turns = ca.collect_turns(records)
    payloads = ca.build_turn_payloads(turns, A, A, "ABC-1-x", "s1", "high", git=fake_git)
    one, bash, two = payloads
    assert [p["metric_name"].split(".")[1] for p in payloads] == ["turn", "tool_usage", "turn"]
    assert one["value"] == 20 and one["timestamp"] == 1796637600000 and one["tags"]["turn"] == "1"
    assert one["tags"]["interrupts"] == "1" and one["tags"]["tool_failures"] == "1"
    assert bash["value"] == 1 and bash["timestamp"] == 1796637610000
    assert {"tool_name": "Bash", "calls": "1", "failures": "1", "turn": "1"}.items() <= bash["tags"].items()
    expected = {"turn": "2", "tokens_output": "8", "context_tokens": "100", "compactions": "1", "model": "claude-x"}
    assert expected.items() <= two["tags"].items() and two["value"] == 20
    assert {"session_id": "s1", "branch": "ABC-1-x", "ticket": "ABC-1", "effort": "high"}.items() <= two[
        "tags"
    ].items()


def test_a_compaction_summary_does_not_turn_the_clock_back():
    summary = {**prompt("This session is being continued"), "isCompactSummary": True}
    records = [at(0, prompt("one")), at(600, prompt("two")), at(660, reply()), at(30, summary), at(670, reply("m2"))]
    turn = ca.collect_turns(records)[2]
    assert (turn.last_ms - turn.first_ms, turn.counts["active_ms"]) == (70_000, 70_000)
    assert ca.collect(records, lambda path, cwd: A).session["active_time_s"] == 70  # the long pause is left out


def test_older_records_after_a_manual_compaction_do_not_count_time_twice():
    records = [at(0, prompt("one")), at(60, reply()), at(3, {**prompt("caveat"), "isMeta": True}), at(90, reply("m2"))]
    assert ca.collect(records, lambda path, cwd: A).session["active_time_s"] == 90


def test_tool_outcomes_are_told_apart():
    errors = {
        "f": "Exit code 2",
        "r": "The user doesn't want to proceed with this tool use.",
        "h": "PreToolUse:Edit hook error: not yet",
        "p": "Permission for this action was denied by the classifier",
        "x": "log: PreToolUse:Edit hook error",  # only quoted in a command's output
    }
    records = [prompt("go")]
    for id_, error in errors.items():
        records += [tool_use(id_, "Edit", file_path=f"{A}/a.py"), tool_result(id_, error=error)]
    assert ca.collect_turns(records)[1].tools["Edit"] == {"calls": 5, "failures": 2, "rejections": 1, "blocked": 2}


def test_tools_mcp_servers_and_skills_are_named():
    names = ["Bash", "mcp__claude_ai_LinearB__get_metrics", "mcp__acme-billing__run", "my tool", None, "mcp__"]
    assert [tool_name(n) for n in names] == ["Bash", "mcp_claude_ai_LinearB", "mcp_acme-billing", "other", "other", "mcp_other"]
    skills = ["docs:release-notes", "/commit", "deploy\n", "apps/web:deploy"]
    expected = ["Skill:docs:release-notes", "Skill:commit", "Skill:deploy", "Skill:apps/web:deploy"]
    assert [tool_name("Skill", s) for s in skills] == expected
    not_names = ["", "commit -m fix it", "me@acme.com", "/Users/me/x/SKILL.md", "docs/SKILL.md", "x" * 200]
    assert {tool_name("Skill", s) for s in not_names} == {"Skill"}


def test_a_skill_the_user_types_counts_but_not_as_a_call_of_the_agent():
    def typed(name, first="message", **extra):
        tags = [f"<command-message>{name}</command-message>", f"<command-name>/{name}</command-name>"]
        text = "\n".join(tags if first == "message" else tags[::-1]) + "\n<command-args>my private text</command-args>"
        return {"type": "user", "cwd": A, "message": {"content": text}, **extra}

    records = [prompt("go"), typed("deploy"), tool_use("a", "Skill", skill="deploy"), typed("docs:notes")]
    records += [typed("model", first="name"), typed("mcp__acme__ask"), typed("deploy", isMeta=True)]
    turn, *sent = ca.build_turn_payloads(ca.collect_turns(records), A, A, git=fake_git)
    assert [(e["tags"]["skill_name"], e["value"], e["tags"]["typed"]) for e in sent] == [
        ("deploy", 2, "1"),
        ("docs:notes", 1, "1"),
    ]
    assert turn["tags"]["tool_calls"] == "1" and turn["tags"]["prompts"] == "1"
    assert "private" not in json.dumps(sent)


def test_a_late_result_counts_for_the_turn_that_made_the_call():
    carried = {}
    ca.collect_turns([prompt("one"), tool_use("a", "Bash", command="x")], 0, carried)
    late = ca.collect_turns([prompt("two"), tool_result("a", error="Exit code 1")], 1, carried)
    assert late[1].tools["Bash"] == {"failures": 1} and not carried["pending"]
    events = ca.build_turn_payloads(late, A, A, git=fake_git)
    assert [(e["metric_name"], e["value"], e["tags"]["turn"]) for e in events] == [
        ("agentic_advisor.turn", 0, "1"),
        ("agentic_advisor.tool_usage", 0, "1"),
        ("agentic_advisor.turn", 0, "2"),
    ]


def test_waiting_for_the_user_is_not_part_of_a_turn():
    idle = {"type": "user", "cwd": A, "message": {"content": "<command-name>/model</command-name>"}}
    assert ca.build_turn_payloads(ca.collect_turns([at(0, idle)], 3), A, A, git=fake_git) == []
    command = {"type": "user", "cwd": A, "message": {"content": "<command-name>/deploy</command-name>"}}
    [part] = ca.collect_turns([at(0, idle), at(900, command), at(930, reply())], 3).items()
    assert part[0] == 3 and (part[1].last_ms - part[1].first_ms, part[1].counts["active_ms"]) == (30000, 30000)
    slow = ca.collect_turns([at(0, prompt("go")), at(10, reply("m1")), at(910, reply("m2"))])[1]
    assert slow.last_ms - slow.first_ms == 910000 and slow.counts["active_ms"] == 10000


def test_a_subagent_counts_for_the_turn_it_ran_in_but_not_for_its_time_or_context():
    sub = at(5, tool_use("s", "Grep", pattern="x"), isSidechain=True)
    sub["message"].update(id="m9", model="claude-y", usage={"input_tokens": 999, "output_tokens": 4})
    records = [
        at(0, prompt("one")),
        at(9, reply("m1", input_tokens=1)),
        at(20, prompt("two")),
        at(30, reply("m2")),
        sub,
    ]
    turns = ca.collect_turns(records)
    assert dict(turns[1].tools) == {"Grep": {"calls": 1}} and not turns[2].tools
    assert turns[1].context_tokens == 1 and turns[1].last_ms - turns[1].first_ms == 9000
    assert turns[1].usage["m9"][1]["output_tokens"] == 4


def test_turns_are_sent_without_a_remote_but_never_for_nobody(monkeypatch):
    monkeypatch.setattr(hooklib, "_account_email", lambda: "")
    turns = ca.collect_turns([prompt("go")])
    [event] = ca.build_turn_payloads(turns, "/tmp", git=lambda c, *a: "me@x.io" if a[-1] == "user.email" else "")
    assert event["entity"] == {"contributor_email": "me@x.io"} and "repo" not in event["tags"]
    assert ca.build_turn_payloads(turns, "/tmp", git=lambda c, *a: "") == []


def test_a_reply_that_outlasts_its_turn_is_counted_once():
    records = [at(0, prompt("one")), at(5, reply("m1", output_tokens=1)), at(6, prompt("two"))]
    turns = ca.collect_turns([*records, at(7, reply("m1", output_tokens=9))])
    assert turns[1].usage["m1"][1]["output_tokens"] == 9 and not turns[2].usage
    assert turns[1].worked and not turns[2].worked and not turns[2].context_tokens


def test_a_long_history_sends_only_the_latest_turns():
    events = ca.build_turn_payloads(ca.collect_turns([prompt(str(i)) for i in range(50)]), A, A, git=fake_git)
    assert [e["tags"]["turn"] for e in events] == [str(n) for n in range(41, 51)]


def test_the_value_is_active_time_and_the_wall_clock_is_a_tag():
    turns = ca.collect_turns([at(0, prompt("go")), at(10, reply("m1")), at(910, reply("m2"))])
    [event] = ca.build_turn_payloads(turns, A, A, git=fake_git)
    assert event["value"] == 10 and event["tags"]["duration_s"] == "910"


def test_late_subagent_work_and_results_keep_the_time_they_happened():
    carried = {"pending": {"a": [1, "Bash"]}}
    late = at(5, reply("m9", output_tokens=1), isSidechain=True)
    turns = ca.collect_turns([at(60, prompt("three")), late, at(70, tool_result("a", error="Exit code 1"))], 2, carried)
    events = ca.build_turn_payloads(turns, A, A, git=fake_git)
    assert [(e["tags"]["turn"], e["timestamp"] - 1796637600000) for e in events] == [
        ("1", 70000),
        ("1", 70000),
        ("2", 5000),
        ("3", 60000),
    ]


def test_what_comes_after_a_report_still_counts_for_its_turn(tmp_path):
    transcript, state = tmp_path / "t.jsonl", tmp_path / "s.activity"

    def report(*records):
        with transcript.open("a") as f:
            f.writelines(json.dumps(r) + "\n" for r in records)
        return ca._collect_window(str(transcript), str(state))[2]

    report(at(0, prompt("one")), at(5, reply("m1", output_tokens=1)), at(20, prompt("two")), at(25, reply("m2")))
    sub = tmp_path / "t" / "subagents" / "a.jsonl"
    sub.parent.mkdir(parents=True)
    sub.write_text(json.dumps(at(10, tool_use("s", "Grep", pattern="x"), isSidechain=True)) + "\n")
    late = report(at(30, reply("m1", output_tokens=9)))
    assert list(late) == [1] and dict(late[1].tools) == {"Grep": {"calls": 1}}
    assert late[1].usage["m1"][1]["output_tokens"] == 8  # the first report had 1


def test_another_agent_reports_under_its_own_name():
    code = "import sys; sys.path.insert(0, sys.argv[1]); import coding_activity as c; print(c.SOURCE)"
    hooks = str(pathlib.Path(ca.__file__).parent)
    for name, source in (("kiro", "kiro"), ("", "claude-code")):
        env = {**os.environ, "AGENTIC_ADVISOR_SOURCE": name}
        out = subprocess.run([sys.executable, "-c", code, hooks], env=env, capture_output=True, text=True)
        assert out.stdout.strip() == source


@pytest.mark.parametrize("cut", [1, 2, 3, 4])
def test_a_turns_time_does_not_depend_on_when_it_is_reported(cut):
    records = [at(0, prompt("one")), at(10, reply("m1", output_tokens=1)), at(20, tool_use("a", "Bash", command="x"))]
    records += [at(35, tool_result("a")), at(40, reply("m2", output_tokens=1))]
    carried = {}
    parts = [ca.collect_turns(records[:cut], 0, carried)[1]]
    carried = json.loads(json.dumps(carried))  # as the state file keeps it
    parts.append(ca.collect_turns(records[cut:], 1, carried)[1])
    assert sum(t.counts["active_ms"] for t in parts) == sum(t.last_ms - t.first_ms for t in parts) == 40_000


def test_waiting_for_the_user_after_a_report_is_not_the_turns_time():
    carried = {}
    ca.collect_turns([at(0, prompt("one")), at(10, reply("m1"))], 0, carried)
    t = ca.collect_turns([at(60, prompt("<command-name>/cost</command-name>"))], 1, carried)[1]
    assert t.counts["active_ms"] == 0 and t.first_ms == t.last_ms


def test_a_long_pause_after_a_report_counts_in_the_duration_only():
    carried = {}
    ca.collect_turns([at(0, prompt("one")), at(10, reply("m1"))], 0, carried)
    t = ca.collect_turns([at(910, reply("m2"))], 1, carried)[1]
    assert t.counts["active_ms"] == 0 and t.last_ms - t.first_ms == 900_000


def test_a_late_reply_of_an_older_turn_keeps_the_newer_turns_clock():
    carried = {}
    records = [at(0, prompt("one")), at(5, reply("m1")), at(10, prompt("two")), at(15, reply("m2"))]
    first = ca.collect_turns(records, 0, carried)
    carried = json.loads(json.dumps(carried))
    second = ca.collect_turns([at(16, reply("m1")), at(20, reply("m2"))], 2, carried)
    assert first[2].counts["active_ms"] + second[2].counts["active_ms"] == 10_000


def test_two_reports_of_one_turn_never_share_a_time():
    carried, times = {}, []
    for second in (900, 910):
        turns = ca.collect_turns([at(second, reply(f"m{second}", output_tokens=1))], 1, carried)
        times += [
            e["timestamp"] for e in ca.build_turn_payloads(turns, A, A, git=fake_git) if "turn" in e["metric_name"]
        ]
    assert len(times) == len(set(times)) == 2


def test_an_empty_window_sends_nothing_but_tokens_alone_do():
    end = [{"type": "user", "cwd": A, "message": {"content": "<command-name>/exit</command-name>"}}]
    zero = {"type": "assistant", "cwd": A, "message": {"id": "m0", "model": "<synthetic>", "usage": {"output_tokens": 0}, "content": []}}
    used = {"type": "assistant", "cwd": A, "message": {"id": "m1", "model": "claude-x", "usage": {"output_tokens": 3}, "content": []}}

    assert ca.build_payloads(*ca.collect(end, fake_root), git=fake_git) == []
    assert ca.build_payloads(*ca.collect(end + [zero], fake_root), git=fake_git) == []
    assert [p["tags"]["tokens_output"] for p in ca.build_payloads(*ca.collect([used], fake_root), git=fake_git)] == ["3"]


def test_lines_a_script_wrote_in_another_repo_are_reported_from_its_commit(tmp_path):
    session, other = tmp_path / "session", tmp_path / "other"
    _repo(session)("remote", "add", "origin", "git@github.com:org/session.git")
    git = _repo(other)
    git("remote", "add", "origin", "git@github.com:org/other.git")
    (other / "f.txt").write_text("1\n2\n")
    git("add", ".")
    git("commit", "-m", "x", at=1796601602)  # 2026-12-07T00:00:02Z
    call = tool_use("b1", "Bash", command=f"set -e\ncd {other}\npython3 edit.py\ngit commit -qam x")
    result = tool_result("b1", {"stdout": ""}, cwd=str(session))
    call.update(cwd=str(session), timestamp="2026-12-07T00:00:00.500Z")
    result.update(timestamp="2026-12-07T00:00:05.000Z")
    transcript = tmp_path / "s.jsonl"
    transcript.write_text("".join(json.dumps(r) + "\n" for r in (call, result)))

    events = [e for _, e in ca.report(str(transcript), str(tmp_path / "s.activity"), "") if "commits" in e["tags"]]

    assert [(e["tags"]["repo"], e["value"]) for e in events] == [("other", 0)]
    keys = ("commits", "committed_lines_added", "committed_lines_deleted", "lines_added_total")
    assert [events[0]["tags"][k] for k in keys] == ["1", "2", "0", "0"]


if __name__ == "__main__":
    pytest.main(globals())
