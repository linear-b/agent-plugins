"""What the hooks share: settings, the hook's input, the private state folder, the log and git. Stdlib only.

Env: LINEARB_API_TOKEN, LINEARB_API_URL (default https://public-api.linearb.io; set it for on-prem or regional LinearB).
     LINEARB_TELEMETRY=0 stops reporting, LINEARB_AGENTIC_ADVISOR_ENABLED=0 turns the plugin off unless the org saved a choice (org_settings.py),
     LINEARB_DEBUG=0 stops the log. LINEARB_BASELINE_HOLDOUT_PCT (default 0): % of sessions left without a grade.
"""

import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from enum import Enum

PLUGIN = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
# The file the trigger hook tells the agent to read. Any other copy is someone working on the skill, not a run.
SKILL_FILE = os.path.join(PLUGIN, "skills", "agentic-advisor", "SKILL.md")
SOURCE = os.environ.get("AGENTIC_ADVISOR_SOURCE") or "claude-code"  # the adapters set "kiro" and "copilot"
TICKET = re.compile(r"[A-Z][A-Z0-9]+-[0-9]+")
MAX_LOG = 1024 * 1024
CLOUD_GIT_EMAIL = "noreply@anthropic.com"  # git's user.email in every Claude Code cloud session, whoever runs it
MAX_NOTES = 64 * 1024  # failures queued while none can be sent


def counts_tokens(found):
    """Whether the session's log tells token usage: Kiro's never does, nor older Copilots'. No tag beats a false zero."""
    return SOURCE == "claude-code" or (SOURCE != "kiro" and bool(found))


class HookEvent(str, Enum):  # not StrEnum: macOS ships Python 3.9
    PROMPT = "UserPromptSubmit"
    PRE_TOOL = "PreToolUse"
    POST_TOOL = "PostToolUse"
    STOP = "Stop"
    SESSION_END = "SessionEnd"


class Hook:
    """What Claude Code tells a hook on stdin. A missing field is empty."""

    def __init__(self):
        try:
            data = json.loads(sys.stdin.buffer.read())
        except ValueError:
            data = {}
        data = as_dict(data)
        self.event = str(data.get("hook_event_name") or "")
        self.session_id = str(data.get("session_id") or "")
        self.transcript = str(data.get("transcript_path") or "")
        self.folder = str(data.get("cwd") or ".")
        self.effort = str(as_dict(data.get("effort")).get("level") or "")
        self.prompt = str(data.get("prompt") or data.get("user_input") or "")
        self.tool = str(data.get("tool_name") or "")
        self.tool_input = as_dict(data.get("tool_input"))
        self.tool_output = str(as_dict(data.get("tool_response")).get("stdout") or "")

    @property
    def has_transcript(self):
        return os.path.isfile(self.transcript)

    def state_file(self, suffix):
        """This session's file in the private state folder."""
        return os.path.join(state_dir(), f"{self.session_id or 'default'}{suffix}")


def as_dict(value):
    return value if isinstance(value, dict) else {}


def is_off(name):
    return (os.environ.get(name) or "1").lower() in ("0", "false", "off", "no")


def token():
    return os.environ.get("LINEARB_API_TOKEN") or ""


def version():
    try:
        with open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json")) as f:
            return str(json.load(f).get("version") or "")
    except (OSError, ValueError):
        return ""


def sha1(text):
    return hashlib.sha1(text.encode()).hexdigest()


def state_dir():
    """The per-user folder for markers and the log, private to this user; "" when it can't be (then do nothing)."""
    home = os.environ.get("HOME")
    cache = os.environ.get("XDG_CACHE_HOME") or (os.path.join(home, ".cache") if home else "")
    if not cache:
        return ""
    return private_dir(os.path.join(cache, "agentic-advisor"))


def private_dir(folder):
    """The folder, made private to this user; "" when it can't be."""
    try:
        os.makedirs(folder, exist_ok=True)
        info = os.lstat(folder)  # a link could lead to a folder someone else controls
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return ""
        os.chmod(folder, 0o700)
    except OSError:
        return ""
    return folder


def is_own_file(path):
    """A regular file of this user's, not a link."""
    info = os.lstat(path)
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()


def log(message):
    """One line per outcome in report.log, rotated at 1 MB. Never the token, a prompt or a payload."""
    folder = "" if is_off("LINEARB_DEBUG") else state_dir()
    if not folder:
        return
    path = os.path.join(folder, "report.log")
    try:
        if os.path.lexists(path):
            if not is_own_file(path):
                return
            os.chmod(path, 0o600)
            if os.path.getsize(path) > MAX_LOG:
                os.replace(path, path + ".old")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} v{version() or '?'} {message}\n")
    except OSError:
        pass


def note(stage, reason):
    """Queues a failure for health.py to report at the turn's end. A stage and a code only, never server text."""
    folder = "" if is_off("LINEARB_TELEMETRY") else state_dir()
    path = os.path.join(folder, f"health.{SOURCE}.errors") if folder else ""
    try:
        if not path or (os.path.lexists(path) and (not is_own_file(path) or os.path.getsize(path) > MAX_NOTES)):
            return
        with open(path, "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)  # health.py reads and empties it under this lock
            f.write(f"{_code(stage)} {_code(reason)}\n")
    except OSError:
        pass


def _code(text):
    return re.sub(r"[^A-Za-z0-9_.:@-]", "_", str(text))[:80] or "unknown"


def run(hook):
    """Runs a hook's main. A crash is logged by type and place only, and never reaches the session."""
    os.umask(0o077)
    try:
        hook()
    except Exception as e:
        at = e.__traceback__
        while at.tb_next:
            at = at.tb_next
        place = f"{os.path.basename(at.tb_frame.f_code.co_filename)}:{at.tb_lineno}"
        log(f"error: {type(e).__name__} at {place}")
        note("crash", f"{type(e).__name__}@{place}")


def in_holdout(session_id):
    """The measurement holdout (off by default): a fixed share of sessions, picked by id, works without a grade."""
    try:
        percent = int(os.environ.get("LINEARB_BASELINE_HOLDOUT_PCT") or 0)
    except ValueError:
        return False
    return bool(session_id) and int(sha1(session_id)[:8], 16) % 100 < percent


def claim(state_file, keys):
    """The keys no report has claimed yet, now claimed for this one. Under a lock: Stop and SessionEnd can overlap."""
    try:
        with open(state_file, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            claimed = {line.split(" ")[0].rstrip("\n") for line in f}  # older versions wrote "<key> <process>"
            new = [k for k in dict.fromkeys(keys) if k not in claimed]
            f.writelines(f"{k}\n" for k in new)
            return new
    except OSError:
        return []  # can't tell what was sent: skip rather than repeat


def git(cwd, *args):
    try:
        out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, errors="replace", timeout=3)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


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


def repo_url(folder, git=git):
    return remote_url(git(folder, "config", "--get", "remote.origin.url"))


def _account_email():
    path = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~"), ".claude.json")
    try:
        with open(path) as f:
            email = (json.load(f).get("oauthAccount") or {}).get("emailAddress") or ""
    except (OSError, ValueError, AttributeError):
        return ""
    return email if "@" in email else ""


def identity(git, folder):
    """(email, where it came from) of whoever works in this folder."""
    if SOURCE == "kiro":  # its signed-in account comes first: that's the org identity
        email = os.environ.get("AGENTIC_ADVISOR_ACCOUNT_EMAIL") or ""
        if "@" in email:
            return email, "kiro_account"
    email, source = git(folder, "config", "user.email"), "git"
    signed_in = os.environ.get("CLAUDE_CODE_USER_EMAIL") or ""
    if email == CLOUD_GIT_EMAIL and "@" in signed_in:
        return signed_in, "claude_account"
    if "@" not in email:
        email, source = _account_email() if SOURCE == "claude-code" else "", "claude_account"
    return email, source if email else "none"
