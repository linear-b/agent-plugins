"""What a Bash command does with git, read from its text. Stdlib only."""

import os
import re

# Only where a command starts, so a word inside a quoted script or string doesn't match.
START = r"(?:^|[;&|(\n])[^\S\n]*(?:(?:then|do|else|\{)\s+)?"
VALUE = r"""(?:"[^"]*"|'[^']*'|\\.|[^\s"';&|\\])+"""
WORD = r"""(?:"[^"]*"|'[^']*'|\\.|[^\s;&|()"'\\])+"""  # a VALUE that also ends at a parenthesis
WITH_VALUE = r"(?:-[cC]|--git-dir|--work-tree|--namespace)\s"  # each option matches one way only, or this backtracks
OPTION = rf"(?:{WITH_VALUE}\s*{VALUE}|(?!{WITH_VALUE})-[\w-]+(?:={VALUE})?)\s+"
# Env vars before git and options before the subcommand (`GIT_PAGER=cat git --no-pager -C x stash pop`) are skipped.
ENV = rf"(?:\w+=(?:{VALUE})?[^\S\n]+)*"  # on one line: reading on into the next ones gets slow
GIT = START + ENV + rf"git\s+(?:{OPTION})*"


class ShellCommand:
    MAX_DIRS = 10  # folders checked for one command's commits

    HEREDOC = re.compile(r"(<<-?\s*(['\"]?)([^\s'\"<>;&|()]+)\2[^\n]*\n).*?\n[ \t]*\3[ \t]*(?=\n|$)", re.S)
    # Files a checkout, stash or merge rewrites are not the agent's writing.
    TREE_OP = re.compile(
        GIT + r"(?:checkout|switch|stash|pull|merge|rebase|reset|restore|cherry-pick|revert|am|apply|worktree)\b"
    )
    # Claude Code tags a commit from git's output, so a quiet `git commit -q` needs this fallback.
    COMMIT = re.compile(GIT + r"commit\b(?![^;&|\n]*--dry-run)")
    PR_CREATE = re.compile(START + ENV + r"gh\s+pr\s+(?:create|new)\b")
    CD = re.compile(START + rf"(?:(?:cd|pushd)[ \t]+({WORD})|popd\b)")
    # Comments too: they run nothing, and an apostrophe in one opens no quote.
    QUOTED = re.compile(r"""\\.|(?<![^\s;&|(])\#[^\n]*|"(?:[^"\\]|\\.)*"|'[^']*'""", re.S)
    OTHER_GIT_DIR = re.compile(r"\s--(?:git-dir|work-tree)\b")
    GIT_C = re.compile(rf"\s-C\s+({WORD})")
    OTHER_REPO = re.compile(r"\s(?:-R|--repo)\b")
    SUBSHELL = re.compile(r"\([^()]*\)")
    ASSIGNMENT = re.compile(START + rf"(?:export\s+)?(\w+)=({WORD})")
    VARIABLE = re.compile(r"\$(?:(\w+)|\{(\w+)\})")

    def __init__(self, text, cwd=""):
        self.code = self.HEREDOC.sub(r"\1", text)  # a heredoc's body is text being written, not commands that run
        self.code = self.code.replace("$(git rev-parse --show-toplevel)", "$PWD")  # the same repo, so the same credit
        self.cwd = cwd
        self.commit = self.COMMIT.search(self.code)

    @property
    def commits(self):
        return bool(self.commit)

    @property
    def rewrites_tree(self):
        return bool(self.TREE_OP.search(self.code))

    @property
    def commit_dir(self):
        """The folder it commits in, "" when unknown. Without a commit: where it ends up."""
        before = self._before(self.commit)
        steps = self._cds(before)
        if self.commit and self.OTHER_GIT_DIR.search(self.commit.group()):
            return ""
        if self.commit:
            steps += self.GIT_C.findall(self.commit.group())
        return self._resolve(steps, before)

    @property
    def pr_dir(self):
        """The folder it opens a PR from, "" when unknown."""
        before = self._before(self.PR_CREATE.search(self.code))
        steps = self._cds(before)
        if not steps and self.OTHER_REPO.search(self.code):
            steps = self.GIT_C.findall(self.code)[:1]  # `gh pr create -R` works from any folder
        return self._resolve(steps, before)

    @property
    def possible_commit_dirs(self):
        """Every folder it may have committed in. Git then tells which of them got a commit."""
        steps, own = (found[: self.MAX_DIRS] for found in (self._cds(self.code), self.GIT_C.findall(self.code)))
        commit_dir = self.commit_dir
        dirs = [self.cwd, commit_dir] + [self._resolve(steps[: i + 1], self.code) for i in range(len(steps))]
        starts = [d for d in dict.fromkeys(dirs) if d]  # `(cd b && …); (cd c && …)`: c is next to b, not in it
        dirs += [self._resolve([step], self.code, d) for step in steps + own for d in starts]
        return list(dict.fromkeys(d for d in dirs if d and (d == commit_dir or os.path.isdir(d))))[: self.MAX_DIRS]

    def _cds(self, code):
        """Where each `cd` goes, without those in quoted text or comments. A `popd` goes back, like `cd -`."""
        quoted = {i for q in self.QUOTED.finditer(code) for i in range(*q.span())}
        return [m[1] or "-" for m in self.CD.finditer(code) if m.start() not in quoted]

    def _before(self, match):
        """The code before this match, without closed subshells: their `cd` is over."""
        code, closed = self.code[: match.start()] if match else self.code, 1
        while closed:  # from the inside out
            code, closed = self.SUBSHELL.subn("", code)
        return code

    def _resolve(self, steps, code, folder=None):
        """The folder after these `cd` steps, or "" when one can't be known from the command's text."""
        folder = self.cwd if folder is None else folder
        if not steps:
            return folder
        env = {**os.environ, "PWD": self.cwd}

        def fill(word):
            return self.VARIABLE.sub(lambda m: env.get(m[1] or m[2], m[0]), re.sub(r"\\(.)|['\"]", r"\1", word))

        for name, value in self.ASSIGNMENT.findall(code):
            env[name] = fill(value)
        for step in map(fill, steps):  # lazy, so each step sees the PWD the one before it left
            step = os.path.expanduser(step)
            known = step != "-" and "$" not in step and "`" not in step and (folder or os.path.isabs(step))
            folder = os.path.join(folder, step) if known else ""  # unknown until a `cd` to a full path
            env["PWD"] = folder or "$PWD"
        return folder
