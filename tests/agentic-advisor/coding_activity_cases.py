"""Unit tests for hooks/coding_activity.py. Stdlib only: run directly with python3 (CI has no pytest)."""
import contextlib
import importlib.util
import inspect
import io
import os
import shutil
import sys
import tempfile
import traceback
import types
import json
import pathlib
import subprocess
import time


sys.dont_write_bytecode = True  # keep __pycache__ out of the shipped hooks folder
_spec = importlib.util.spec_from_file_location(
    "coding_activity", pathlib.Path(__file__).parents[2] / "plugins" / "agentic-advisor" / "hooks" / "coding_activity.py"
)
ca = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ca)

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


def test_git_options_and_env_vars_do_not_hide_a_tree_command():
    for cmd in ("git --no-pager stash pop", "git -c core.pager=cat -C x stash pop", "GIT_PAGER=cat git stash pop",
                "git --git-dir /x stash pop", 'GIT_SEQUENCE_EDITOR="sed -i x" git rebase -i'):  # fmt: skip
        assert ca.ShellCommand(cmd).rewrites_tree, cmd
    for cmd in ("git --no-pager diff", "git log --grep checkout", "echo git stash pop"):
        assert not ca.ShellCommand(cmd).rewrites_tree, cmd
    assert ca.ShellCommand('git -c user.name="A B" commit -m x').commits


def test_the_command_folder_is_found_behind_options_and_in_quotes():
    for cmd in ("git --no-pager -C /w/repo-b commit -qm x", "git -c a.b=c -C '/w/repo-b' commit -qm x", 'cd "/w/repo-b" && git commit'):
        assert ca.ShellCommand(cmd, A).commit_dir == B, cmd
    assert ca.ShellCommand("cd '/w/my repo' && ls", A).commit_dir == "/w/my repo"
    assert ca.ShellCommand("git commit -C HEAD", A).commit_dir == A


def test_many_git_options_do_not_slow_the_match():
    start = time.monotonic()
    for option in ("--ab ", "-C ", "-c -C ", "--ab=x ", "--git-dir ", "-C $(x ", "-c 'a' ", '-c "a ', "-c a=$x"):
        shell = ca.ShellCommand("git " + option * 200 + "x", A)
        assert not shell.rewrites_tree and shell.commit_dir and shell.pr_dir
    for part in ("(", "cd ", "cd x;", "A=$A;", "'", "$(", "(cd x) ", "\n", "A=b\n", "# '", "a\\ "):
        shell = ca.ShellCommand(part * 2000 + "git commit", A)
        assert shell.commit_dir is not None and shell.pr_dir is not None
        shell.possible_commit_dirs
    assert time.monotonic() - start < 5  # runaway matching takes minutes; CI machines are slow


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


def test_the_folder_a_command_commits_in():
    for command, folder in (
        ("git commit -m x", A),
        ("set -e\ncd /w/repo-b\ngit commit -m x", B),
        ("make lint; cd '/w/repo-b'; git commit -m x", B),
        ("cd /w/repo-a && make && cd /w/repo-b && git commit -m x", B),
        ("cd /w/repo-b && git commit -m x && cd /w/repo-a", B),
        ("cd /w && cd repo-b && git commit -m x", B),
        ("(cd /w/repo-b && git commit -m x)", B),
        ("(cd /w/repo-b && make) && git commit -m x", A),
        ("git -C /w/repo-b add . && git --no-pager -C /w/repo-b commit -m x", B),
        ("git -C /w/repo-b log -1; git commit -m x", A),
        ("git -C /w/repo-b push && gh pr create --fill", A),
        ("git -C /w/repo-b push && gh pr create --fill -R org/repo-b", B),
        ("cd /w/repo-b && ls && cd - && git commit -m x", ""),
        ("pushd /w/repo-b && git commit -m x", B),
        ("{ cd /w/repo-b; git commit -m x; }", B),
        ('W="$(cd /w/repo-b && pwd)"; git commit -m x', A),
        ('cd "$PWD" && git commit -m x', A),
        ('cd /w && cd "$PWD/repo-b" && git commit -m x', B),
        ("cd /w/my\\ repo && git commit -m x", "/w/my repo"),
        ('cd "$(git rev-parse --show-toplevel)" && gh pr create --fill', A),
        ('R=$(git rev-parse --show-toplevel); cd /w/repo-b && git push; cd "$R" && gh pr create --fill', A),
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
        ('for r in a b; do git -C "/w/$r" commit -m x; done', ""),
        ("cd /w/repo-b\ngh pr create --fill", B),
        ('R=/w; W="$R/repo-b"\ncd "$W" && git commit -m x', B),
        ('R=/w; cd "${R}"/repo-b && git commit -m x', B),
        ('cd "$UNSET_IN_TEST" && git commit -m x', ""),
        ('W=/w/repo-b/src; cd "${W%/*}" && git commit -m x', ""),
        ("W=$(mktemp -d); cd $W && git commit -m x", ""),
        ("W=`mktemp -d`; cd $W && git commit -m x", ""),
        ("for r in a b; do cd /w/$r && git commit -m x; done", ""),
    ):
        shell = ca.ShellCommand(command, A)
        assert (shell.commit_dir if shell.commits else shell.pr_dir) == folder, command


def test_a_pr_goes_to_the_folder_it_was_opened_from():
    command = "cd /w/repo-a && git commit -qm x && cd /w/repo-b && gh pr create --fill"
    records = [
        tool_use("b1", "Bash", command=command),
        tool_result("b1", {"gitOperation": {"pr": {"number": 7, "action": "created"}}}),
    ]
    found = counts(records)

    assert (found[A]["commits"], found[B]) == (1, {"prs": 1})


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
    git("init", "-q")
    git("checkout", "-q", "-b", "trunk")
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
    assert find(str(repo), 5000, 5001) is None
    assert find(str(tmp_path / "gone"), 1000, 4001) is None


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
    git("checkout", "-q", "trunk", at=3000)
    git("merge", "--no-ff", "other", at=3000)
    git("reset", "-q", "--hard", "HEAD^", at=3500)
    git("merge", "--no-ff", "--no-commit", "other", at=4000)
    git("commit", "-m", "merge by hand", at=4000)

    assert ca.make_find_commits([])(str(repo), 3000, 3001) is None
    assert ca.make_find_commits([])(str(repo), 4000, 4001) == [(0, 0)]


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
        call, result = tool_use(f"b{i}", "Bash", command=command.format(b=b)), tool_result(f"b{i}", {"stdout": ""}, error)
        call.update(cwd=str(a), timestamp="2026-12-07T00:00:00.500Z")
        result.update(cwd=str(a), timestamp="2026-12-07T00:00:05.000Z")
        records += [call, result]
    repos, *_ = ca.collect(records, ca.make_repo_root(), find_commits=ca.make_find_commits([]))
    return {os.path.basename(r): (v.counts["commits"], v.counts["committed_lines_added"]) for r, v in repos.items()}


def test_git_decides_which_repo_got_the_commit():
    for command, expected in (
        ("(cd {b} && ls); git commit -qm x", {"a": (1, 1)}),
        ("cd {b} && ls && cd - && git commit -qm x", {"a": (1, 1)}),
        ("if true; then cd {b}; fi; git commit -qm x", {"b": (1, 2)}),
        ("cd {b} && git commit -qm x && cd ../a && git commit -qm x", {"a": (1, 1), "b": (1, 2)}),
        ("cd {b} && git commit -qm x", {"b": (1, 2)}),
        ("cd {b}/.. && git -C b commit -qm x && cd /", {"b": (1, 2)}),
        ("cd {b}/..; (cd a && git commit -qm x); (cd b && git commit -qm x)", {"a": (1, 1), "b": (1, 2)}),
        ("cd {b}/tmp && git commit -qm x && rm -r {b}/tmp", {"b": (1, 2)}),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            assert _commit_calls(pathlib.Path(tmp), [command], expected) == expected, command


def test_a_commit_counts_even_when_the_command_fails_after_it(tmp_path):
    error = "Exit code 1: expected a hook error"  # the command's own output, not a hook's message
    assert _commit_calls(tmp_path, ["git commit -qm x && make test"], "a", error=error) == {"a": (1, 1)}


def test_a_commit_made_while_a_call_was_turned_down_is_not_the_agents():
    for error in (REJECT, "PreToolUse:Bash hook error: not now"):
        with tempfile.TemporaryDirectory() as tmp:
            assert _commit_calls(pathlib.Path(tmp), ["git commit -qm x"], "a", error=error) == {}, error


def test_folders_that_do_not_exist_do_not_crowd_out_real_ones(tmp_path):
    names = [f"r{i}" for i in range(8)]
    for name in names:
        (tmp_path / name).mkdir()
    command = "; ".join(f"(cd {name} && git commit -qm x)" for name in names)

    assert {str(tmp_path / name) for name in names} <= set(ca.ShellCommand(command, str(tmp_path)).possible_commit_dirs)


def test_commits_of_parallel_calls_count_once_each(tmp_path):
    commands = ["cd {b} && git commit -qm x", "git commit -qm x"]  # the first one's folders include the second's

    assert _commit_calls(tmp_path, commands, "ab") == {"a": (1, 1), "b": (1, 2)}


def test_lines_a_script_wrote_in_another_repo_are_reported_from_its_commit(tmp_path, capsys):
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

    ca.main(["", str(transcript), str(tmp_path / "s.activity"), "1.0", ""])
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    assert [(e["tags"]["repo"], e["value"]) for e in events] == [("other", 0)]
    keys = ("commits", "committed_lines_added", "committed_lines_deleted", "lines_added_total")
    assert [events[0]["tags"][k] for k in keys] == ["1", "2", "0", "0"]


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
    payloads = ca.build_payloads(*ca.collect(records, fake_root), "1.0", "high", git=fake_git, now_ms=9)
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
    assert a["metric_name"] == "agentic_advisor.coding_activity" and a["value"] == 1
    assert sorted(p["timestamp"] for p in payloads) == [8, 9]  # one time each, or one would replace the other
    assert a["entity"] == {"repo_url": "https://github.com/org/repo-a.git", "contributor_email": "dev@example.com"}
    assert {
        k: a["tags"][k] for k in ("branch", "ticket", "effort", "plugin_version", "files_touched", "file_types")
    } == {
        "branch": "ABC-12-thing",
        "ticket": "ABC-12",
        "effort": "high",
        "plugin_version": "1.0",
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


def test_an_empty_window_sends_nothing_but_tokens_alone_do():
    end = [{"type": "user", "cwd": A, "message": {"content": "<command-name>/exit</command-name>"}}]
    zero = {"type": "assistant", "cwd": A, "message": {"id": "m0", "model": "<synthetic>", "usage": {"output_tokens": 0}, "content": []}}
    used = {"type": "assistant", "cwd": A, "message": {"id": "m1", "model": "claude-x", "usage": {"output_tokens": 3}, "content": []}}

    assert ca.build_payloads(*ca.collect(end, fake_root), git=fake_git) == []
    assert ca.build_payloads(*ca.collect(end + [zero], fake_root), git=fake_git) == []
    assert [p["tags"]["tokens_output"] for p in ca.build_payloads(*ca.collect([used], fake_root), git=fake_git)] == ["3"]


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


def test_remote_url_is_normalized_without_credentials():
    for raw, url in [
        ("git@github.com:org/r.git", "https://github.com/org/r.git"),
        ("ssh://git@github.com/org/r", "https://github.com/org/r.git"),
        ("https://user:tok@github.com/org/r/", "https://github.com/org/r.git"),
        ("/local/path", ""),
    ]:
        assert ca.remote_url(raw) == url, raw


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


def test_a_report_waits_for_another_report_of_the_same_session(tmp_path, capsys):
    import fcntl

    transcript, state = tmp_path / "s.jsonl", tmp_path / "s.activity"
    transcript.write_text(json.dumps({"type": "user", "cwd": A, "message": {"content": "go"}}) + "\n")
    saved = ca.LOCK_TRIES
    ca.LOCK_TRIES = 2
    try:
        with open(f"{state}.lock", "a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            ca.main(["", str(transcript), str(state), "1.0", ""])
    finally:
        ca.LOCK_TRIES = saved

    assert capsys.readouterr().out == "" and not state.exists()  # nothing read, so the next report still has it


def prompt(text, **extra):
    return {"type": "user", "cwd": A, "sessionId": "s-1", "message": {"content": text}, **extra}


INTERRUPT = {
    "type": "user",
    "cwd": A,
    "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]},
}
REJECT = "The user doesn't want to proceed with this tool use. The tool use was rejected."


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


def test_main_reports_each_window_once(tmp_path, capsys):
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

    ca.main(["", str(transcript), str(state), "1.0", ""])
    first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    ca.main(["", str(transcript), str(state), "1.0", ""])

    assert [(p["tags"]["repo"], p["value"]) for p in first] == [("demo", 2)]
    assert first[0]["tags"]["lines_added_total"] == "2"
    assert capsys.readouterr().out == ""


class _MonkeyPatch:
    def __init__(self):
        self._env = {}

    def setenv(self, k, v):
        self._env.setdefault(k, os.environ.get(k))
        os.environ[k] = v

    def undo(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._env = {}


class _CapSys:
    def __init__(self):
        self.buf = io.StringIO()

    def readouterr(self):
        out = self.buf.getvalue()
        self.buf.seek(0)
        self.buf.truncate()
        return types.SimpleNamespace(out=out)


if __name__ == "__main__":
    passed = failed = 0
    for name, fn in list(globals().items()):
        if not (name.startswith("test_") and callable(fn)):
            continue
        params = inspect.signature(fn).parameters
        mp, cap, tmp = _MonkeyPatch(), _CapSys(), tempfile.mkdtemp()
        kwargs = {"monkeypatch": mp, "capsys": cap, "tmp_path": pathlib.Path(tmp)}
        try:
            with contextlib.redirect_stdout(cap.buf):
                fn(**{k: kwargs[k] for k in params})
            passed += 1
            print(f"ok   {name}")
        except Exception:
            failed += 1
            print(f"FAIL {name}")
            traceback.print_exc()
        finally:
            mp.undo()
            time.tzset()
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
