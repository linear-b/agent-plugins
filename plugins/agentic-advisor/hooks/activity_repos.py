"""What the agent did in each repo: lines, edits, commits and PRs, read from the transcript and git. Stdlib only."""

import os
import re
from collections import Counter, defaultdict
from typing import NamedTuple

from activity_turns import MAX_GAP_S
from hooklib import as_dict, git
from shell_command import ShellCommand
from transcript import EDIT_TOOLS, SUBAGENT_TOOLS, blocks, epoch_ms, is_interrupt, is_prompt, message, never_ran
from transcript import sum_tokens, text_of, tool_input

HOOK_BLOCKED = "hook error"  # a hook denied the call before anyone saw it: not a proposed edit


class Repo:
    def __init__(self):
        self.counts = Counter()
        self.files = set()

    def active(self):
        return any(self.counts.values())

    def add_lines(self, source, path, added, deleted):
        """source: "ai" (an edit tool) or "shell" (a command)."""
        self.counts[f"{source}_lines_added"] += added
        self.counts[f"{source}_lines_deleted"] += deleted
        self.files.add(path)


class Collected(NamedTuple):
    repos: dict  # repo root -> Repo
    session: Counter
    tokens: dict  # model -> token Counter
    session_repo: str
    branch: str  # the session repo's
    session_id: str


def make_repo_root(git=git):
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


def make_find_commits(seen, git=git):
    """(repo, start, end) -> (added, deleted) lines of each commit made there in that time (epoch s), None if none was.
    Read from the repo's HEAD log, which keeps commits that were amended or rebased since.
    `seen` (shas) is updated in place, so a commit is counted once even across reports."""
    logs = {}

    def find_commits(repo, start, end):
        if repo not in logs:
            log = git(
                repo, "log", "-g", "-n", "100", "--no-show-signature", "--date=unix", "--format=%H %gd %gs", "HEAD"
            )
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


def collect(records, repo_root, calls=None, context=None, find_commits=lambda repo, start, end: None):
    """Parsed transcript records -> Collected. `calls` and `context` are kept between reports, see _Collector."""
    collector = _Collector(repo_root, {} if calls is None else calls, {} if context is None else context, find_commits)
    for r in records:
        if isinstance(r, dict) and not r.get("isCompactSummary"):  # its timestamp would turn the clock back
            collector.add(r)
    return collector.collected()


class _Collector:
    """`calls` (tool_use id -> what its result needs) is updated in place, so a call whose result lands in a later
    report is still settled then. `context` is carried the same way: the main session's folder (`cwd`), `branch` and
    `session_id`, so a report with only subagent records still knows the repo; its turns so far (`turn`), whether the
    last one was `steered`, and the time of the last record (`last_ms`)."""

    def __init__(self, repo_root, calls, context, find_commits):
        self.repo_root, self.calls, self.context, self.find_commits = repo_root, calls, context, find_commits
        self.repos, self.session = defaultdict(Repo), Counter()
        self.usage = {}  # message id -> (model, usage); a streamed message repeats its usage, keep the last
        self.cwd, self.ms, self.last_main_s = "", 0, 0
        self.edited = set()
        context["last_ms"] = 0
        for key in ("cwd", "branch", "session_id"):
            context.setdefault(key, "")

    def collected(self):
        folder, branch, session_id = (self.context[k] for k in ("cwd", "branch", "session_id"))
        session_repo = self.repo_root(folder, folder) if folder else ""
        return Collected(self.repos, self.session, sum_tokens(self.usage.values()), session_repo, branch, session_id)

    def add(self, r):
        self.cwd = r.get("cwd") or self.cwd  # per record, to resolve that record's relative paths
        self.ms = epoch_ms(r.get("timestamp"))
        self.context["last_ms"] = max(self.context["last_ms"], self.ms)
        if not r.get("isSidechain"):  # a subagent may work in another worktree and branch, inside the session's time
            for key, field in (("cwd", "cwd"), ("branch", "gitBranch"), ("session_id", "sessionId")):
                self.context[key] = r.get(field) or self.context[key]
            self._add_time()
        if r.get("type") == "assistant":
            self._on_reply(message(r))
        elif r.get("type") == "user":
            self._on_user(r, message(r).get("content"))

    def _add_time(self):
        seconds = self.ms // 1000
        if seconds:
            if self.last_main_s and 0 < seconds - self.last_main_s <= MAX_GAP_S:
                self.session["active_time_s"] += seconds - self.last_main_s
            self.last_main_s = max(self.last_main_s, seconds)  # a manual /compact adds older records

    def _on_reply(self, msg):
        if msg.get("id") and isinstance(msg.get("usage"), dict):
            self.usage[msg["id"]] = (msg.get("model") or "", msg["usage"])
        for x in blocks(msg.get("content"), "tool_use"):
            self.session["tool_calls"] += 1
            name = x.get("name")
            if name in SUBAGENT_TOOLS:
                self.session["subagents"] += 1
            elif name == "Bash":
                folder = os.path.join(self.cwd, tool_input(x, "cwd"))  # Kiro's shell tool can name the folder to run in
                self.calls[x.get("id")] = self._shell_call(ShellCommand(tool_input(x, "command"), folder))
            elif name in EDIT_TOOLS:
                repo = self.repo_root(tool_input(x, "file_path") or tool_input(x, "notebook_path"), self.cwd)
                if repo:
                    self.calls[x.get("id")] = {"repo": repo}

    def _shell_call(self, command):
        call = {"dir": command.commit_dir, "pr_dir": command.pr_dir, "start": self.ms // 1000}
        call.update(tree=command.rewrites_tree, commit=command.commits)
        if "commit" in command.code:
            call["dirs"] = command.possible_commit_dirs
        return call

    def _on_user(self, r, content):
        if is_prompt(r, content):
            self.session["turns"] += 1
            self.context["turn"] = self.context.get("turn", 0) + 1
            self.context["steered"] = False
        elif is_interrupt(r, content):
            self.session["interrupts"] += 1
            self._steered()
        settled = [self._settle(x) for x in blocks(content, "tool_result")]
        result = as_dict(r.get("toolUseResult"))
        self._count_edit(result)
        if not any(call.get("tree") for call, _ in settled):
            self._count_shell_edits(result)
        self._count_git(as_dict(result.get("gitOperation")), settled)

    def _steered(self):
        """The user stopped or turned down the agent. Counts once per task, even when it goes on in the next report."""
        if not self.context.get("steered"):
            self.session["turns_steered"] += 1
            self.context["steered"] = True

    def _settle(self, result):
        """(its call, whether it succeeded)"""
        call, failed = self.calls.pop(result.get("tool_use_id"), None) or {}, result.get("is_error")
        error = text_of(result.get("content")) if failed else ""
        turned_down = never_ran(error)
        rejected = turned_down == "rejections"
        if turned_down:
            call["commit"] = False  # it never ran, so a commit made meanwhile is someone else's
        if rejected:
            self.session["tool_rejections"] += 1
            self._steered()
        if call.get("repo") and HOOK_BLOCKED not in error:
            counts = self.repos[call["repo"]].counts
            counts["edits_proposed"] += 1
            if rejected:
                counts["edits_rejected"] += 1
        return call, not failed

    def _count_edit(self, result):
        if not result.get("sameCall"):  # Copilot: a patch's further files
            self.edited = set()  # the repos this call's edit is counted in
        path, patch = result.get("filePath"), result.get("structuredPatch")
        created = result.get("type") == "create"
        repo = self.repo_root(path, self.cwd) if path and ("structuredPatch" in result or created) else ""
        if not repo:
            return
        added, deleted = _patch_lines(patch)
        if created and not patch:
            text = result.get("content") or ""
            added = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
        self.repos[repo].add_lines("ai", path, added, deleted)
        if repo not in self.edited:
            self.edited.add(repo)
            self.repos[repo].counts["edits_applied"] += 1
            self.repos[repo].counts["edits_proposed"] += bool(result.get("sameCall"))  # _settle counted the first file's
        self.repos[repo].counts["edits_user_modified"] += bool(result.get("userModified"))

    def _count_shell_edits(self, result):
        for f in as_dict(result.get("bashEditDiff")).get("files") or []:
            path = (f or {}).get("filePath")
            repo = self.repo_root(path, self.cwd)
            if repo:
                self.repos[repo].add_lines("shell", path, *_patch_lines(f.get("hunks")))

    def _count_git(self, operation, settled):
        shell = next((call for call, _ in settled if "dir" in call), {"dir": self.cwd})
        # A command can fail after its commit (`git commit && make test`): git knows, so ask it then too.
        committed = isinstance(operation.get("commit"), dict)
        if committed or any(call.get("commit") for call, _ in settled):
            succeeded = committed or any(call.get("commit") and ok for call, ok in settled)
            for repo, commits in self._commits(shell, succeeded).items():
                for added, deleted in commits or []:
                    counts = self.repos[repo].counts
                    counts["commits"] += 1
                    counts["committed_lines_added"] += added
                    counts["committed_lines_deleted"] += deleted
        if as_dict(operation.get("pr")).get("action") == "created":
            repo = self.repo_root(shell.get("pr_dir", shell["dir"]), self.cwd)
            if repo:
                self.repos[repo].counts["prs"] += 1

    def _commits(self, shell, succeeded):
        """{repo: (added, deleted) of each commit} this shell call made."""
        roots = (
            dict.fromkeys(self.repo_root(d, self.cwd) for d in shell.get("dirs") or []) if shell.get("start") else {}
        )
        made = {root: self.find_commits(root, shell["start"], self.ms // 1000) for root in roots if root}
        if all(commits is None for commits in made.values()):  # git can't confirm it: trust the command, without lines
            repo = self.repo_root(shell["dir"], self.cwd) if succeeded and shell["dir"] else ""
            made = {repo: [(0, 0)]} if repo else {}
        return made
