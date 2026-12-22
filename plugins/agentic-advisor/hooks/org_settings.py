"""The org's Agentic Advisor settings, as an admin saved them in LinearB, and which value wins on this machine. Stdlib only.

Which value wins: the org's saved setting, then this machine's variable (LINEARB_AGENTIC_ADVISOR_MODES for coding
telemetry, LINEARB_AGENTIC_ADVISOR_ENABLED for effort optimization), then Kiro's saved mode, then the default
(telemetry off, effort optimization on).

Hooks read only a saved copy, never the network: one file per setting in the private state folder, "on" or "off",
none while the org hasn't chosen. The skill reads org/effort-optimization itself. A copy older than 3 hours is
refreshed: in a detached process on Claude Code, inside Kiro's prompt and report hooks with a 2s limit (Kiro kills what a hook
leaves running). A failed refresh keeps the copy; with no copy yet, the machine behaves as before.
"""

import json
import os
import shutil
import subprocess
import time

import hooklib
from hooklib import SOURCE, is_off, log, token

FILES = {"observability": "observability", "effort_optimization": "effort-optimization"}
MAX_AGE_S = 3 * 3600
RETRY_S = 15 * 60  # after a failure that may pass (network, 5xx)
TIMEOUT_S = 2
KILL_S = TIMEOUT_S + 0.5  # a curl stuck past its own -m
MODES_ON = {"observability", "all"}


def observability(modes=None):
    """Coding telemetry. Unchosen, today's rule: the mode is set and the plugin isn't turned off."""
    org = saved("observability")
    if org is not None:
        return org
    modes = os.environ.get("LINEARB_AGENTIC_ADVISOR_MODES") if modes is None else modes
    chosen = MODES_ON & set((modes or "").lower().replace(" ", "").split(","))
    return bool(chosen) and not is_off("LINEARB_AGENTIC_ADVISOR_ENABLED")


def effort_optimization():
    """The skill runs on its own. Unchosen, it follows LINEARB_AGENTIC_ADVISOR_ENABLED (on by default)."""
    org = saved("effort_optimization")
    return org if org is not None else not is_off("LINEARB_AGENTIC_ADVISOR_ENABLED")


def saved(name):
    """True or False as the org saved it; None when it hasn't chosen or no copy was ever fetched."""
    path = _path(FILES[name])
    try:
        if not path or not hooklib.is_own_file(path) or _read("scope") != _scope(_key()):
            return None  # fetched for another org or server
        with open(path) as f:
            return {"on": True, "off": False}.get(f.read().strip())
    except OSError:
        return None


def refresh(wait=False, key=""):
    """Fetches the settings when the copy is older than 3 hours: detached, or with wait (Kiro) within TIMEOUT_S."""
    key = key or _key()
    mark = _path("checked")
    if not key or not mark:
        return
    if _read("scope") not in ("", _scope(key)):  # another org's or server's copy: gone now, so the skill can't read it
        for file in [*FILES.values(), "scope"]:
            _remove(_path(file))
        if wait:  # Kiro refreshes only at a prompt or a turn's end: fetch the new org's now
            _remove(mark)
        elif _due_in(mark) > RETRY_S:  # this org's soon, but two orgs in turn don't refetch on every hook
            _stamp(mark, RETRY_S)
    if not shutil.which("curl") or (SOURCE == "kiro" and not wait) or _due_in(mark) > 0:
        return
    _stamp(mark, RETRY_S)  # claimed, but a fetch that dies is tried again soon
    if wait:
        return _fetch(key, mark)
    if os.fork():
        return
    try:
        os.setsid()
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        _fetch(key, mark)
    finally:
        os._exit(0)


def _fetch(key, mark):
    from events import API_URL  # only here: most hook runs don't refresh

    command = ["curl", "-sS", "-m", str(TIMEOUT_S), "-w", "\n%{http_code}", "-H", "@-"]
    command.append(f"{API_URL}/api/v1/agentic-advisor/settings")
    try:
        out = subprocess.run(
            command, input=f"x-api-key: {key}\n", capture_output=True, text=True, errors="replace", timeout=KILL_S
        )
        body, _, code = out.stdout.rpartition("\n")
    except (OSError, subprocess.SubprocessError):
        body, code = "", ""
    try:
        answer = json.loads(body) if code == "200" else None
    except ValueError:
        answer = None
    if not isinstance(answer, dict):  # never "not chosen": keep the copy
        # A refused key or a server without the route won't change soon; anything else is tried again sooner.
        _stamp(mark, MAX_AGE_S if code in ("401", "403", "404") else RETRY_S)
        why = "unreadable answer" if code == "200" else f"HTTP {code or 'none'}"
        hooklib.note("settings", "unreadable" if code == "200" else f"http_{code or '000'}")
        return log(f"settings: refresh failed ({why}), kept the saved copy")
    if _read("scope") != _scope(key):  # another org's choices don't carry over
        for file in FILES.values():
            _remove(_path(file))
        _write(_path("scope"), _scope(key))
    for name, file in FILES.items():
        value = answer.get(name, "")
        if value is None:
            _remove(_path(file))
        elif isinstance(value, bool):
            _write(_path(file), "on" if value else "off")
    _stamp(mark, MAX_AGE_S)
    shown = ", ".join(f"{name}={_shown(saved(name))}" for name in FILES)
    log(f"settings: refreshed ({shown})")


def _shown(value):
    return "unset" if value is None else "on" if value else "off"


def _due_in(mark):
    """Seconds until the next refresh; 0 when there's no mark."""
    try:
        return MAX_AGE_S - (time.time() - os.lstat(mark).st_mtime)
    except OSError:
        return 0


def _key():
    """The shell's token, else the one Kiro's installer saved."""
    try:
        with open(os.path.join(hooklib.PLUGIN, "kiro", "token")) as f:
            return token() or f.read().strip()
    except OSError:
        return token()


def _scope(key):
    """Which server and token the copy came from, without the token."""
    api = (os.environ.get("LINEARB_API_URL") or "https://public-api.linearb.io").rstrip("/")
    return hooklib.sha1(f"{api}\n{key}")[:16] if key else ""


def _read(name):
    path = _path(name)
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _path(name):
    state = hooklib.state_dir()
    folder = hooklib.private_dir(os.path.join(state, "org")) if state else ""
    return os.path.join(folder, name) if folder else ""


def _stamp(path, fresh_s):
    """Marks the copy as fresh for fresh_s more seconds."""
    try:
        with open(path, "a"):
            pass
        now = time.time()
        os.utime(path, (now, now - MAX_AGE_S + fresh_s))
    except OSError:
        pass


def _write(path, text):
    tmp = f"{path}.{os.getpid()}"
    try:
        with open(tmp, "w") as f:
            f.write(text + "\n")
        os.replace(tmp, path)  # the skill never reads half a file
    except OSError:
        _remove(tmp)


def _remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass
