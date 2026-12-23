"""The plugin's own health, as LinearB custom metrics, so a machine that's installed but failing isn't silent. Stdlib only.

One metric, agentic_advisor.health, its kind in a tag:
  install    the first report of a plugin version this machine never reported (Kiro's install.sh sends it at once)
  heartbeat  the first report of the day, with the settings this machine uses
  error      a stage that failed and why (hooklib.note), sent at the end of the turn it happened in; the same stage
             and reason at most once an hour, its value how many times it happened since (Claude Code's
             detached sends fail after this hook ran: those go out at the next report)
Codes and counts only, never a path, prompt or server text. Runs on Stop and SessionEnd: health.py [--install]
"""

import fcntl
import json
import os
import sys
import tempfile
import time

import events
import hooklib
import org_settings
from events import Metric
from hooklib import SOURCE, Hook, HookEvent, log, state_dir, version

RESEND_S = 3600
MAX_VERSIONS = 20


def _paths(folder):
    """(the failure queue, the state file), or None when either is someone else's file or a link."""
    paths = tuple(os.path.join(folder, f"health.{SOURCE}.{n}") for n in ("errors", "json"))
    return None if any(os.path.lexists(p) and not hooklib.is_own_file(p) for p in paths) else paths


def due(now_ms, today, folder):
    """[(tags, value)] due now, recorded as sent: under the queue's lock, so overlapping reports send each once."""
    paths = _paths(folder)
    if not paths:
        return []
    queue, state_path = paths
    with open(queue, "a+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        noted = f.read().split("\n")
        state = _load(state_path)
        found = []
        seen = [v for v in state.get("versions") or [] if isinstance(v, str)]
        if version() not in seen:  # per version: an old session and a new one can run side by side
            found.append(({"kind": "install", "from_version": seen[-1] if seen else ""}, 1))
            state["versions"] = [*seen, version()][-MAX_VERSIONS:]
        if state.get("day") != today:
            found.append(({"kind": "heartbeat"}, 1))
            state["day"] = today
        pending, sent = hooklib.as_dict(state.get("pending")), hooklib.as_dict(state.get("sent"))
        for line in filter(None, noted):
            pending[line] = int(pending.get(line) or 0) + 1
        for key, count in list(pending.items()):
            if now_ms - int(sent.get(key) or 0) < RESEND_S * 1000:
                continue  # sent within the hour: counted until it's due again
            stage, _, reason = key.partition(" ")
            found.append(({"kind": "error", "stage": stage, "reason": reason}, int(count)))
            sent[key] = now_ms
            del pending[key]
        state.update(pending=pending, sent={k: t for k, t in sent.items() if now_ms - t < RESEND_S * 1000})
        if not _save(state_path, state):
            return []  # unsaved, these would repeat every turn: keep the queue for a later report
        f.truncate(0)
    return found


def requeue(payload):
    """A health event whose send may still succeed (no answer, 5xx) is due again at the next report."""
    tags = hooklib.as_dict(payload.get("tags"))
    folder = state_dir()
    paths = _paths(folder) if folder else None
    if not paths:
        return
    queue, state_path = paths
    try:
        with open(queue, "a+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            state = _load(state_path)
            if tags.get("kind") == "install":
                state["versions"] = [v for v in state.get("versions") or [] if v != version()]
            elif tags.get("kind") == "heartbeat":
                state.pop("day", None)
            elif tags.get("kind") == "error":
                key = f"{tags.get('stage')} {tags.get('reason')}"
                pending = hooklib.as_dict(state.get("pending"))
                pending[key] = int(pending.get(key) or 0) + int(payload.get("value") or 0)
                state["pending"] = pending
                hooklib.as_dict(state.get("sent")).pop(key, None)
            _save(state_path, state)
    except OSError:  # this runs in a detached sender: nothing else would see it
        log("health: error: could not requeue a health event")


def settings():
    shown = {True: "on", False: "off"}
    return {
        "observability": shown[org_settings.observability()],
        "effort_optimization": shown[org_settings.effort_optimization()],
        "org_settings": "none" if all(org_settings.saved(n) is None for n in org_settings.FILES) else "saved",
    }


def main():
    install = sys.argv[1:] == ["--install"]
    if not events.can_report("health: "):
        return
    hook = Hook()
    if not install and hook.event not in (HookEvent.STOP, HookEvent.SESSION_END):
        return
    folder = state_dir()
    if not folder:
        return
    now = int(time.time() * 1000)
    found = due(now, time.strftime("%Y-%m-%d", time.gmtime()), folder)
    if not found:
        return
    who = hooklib.identity(hooklib.git, hook.folder)
    url = "" if install else hooklib.repo_url(hook.folder)  # install.sh runs in any folder: not the developer's repo
    branch = hooklib.git(hook.folder, "rev-parse", "--abbrev-ref", "HEAD") if url else ""
    common = settings()
    sent = [
        (f"health {'/'.join(filter(None, (t['kind'], t.get('stage'), t.get('reason'))))}",
         events.event(Metric.HEALTH, value, now, url, who, branch, {**common, **t}))
        for t, value in found
    ]
    events.spread([payload for _, payload in sent])
    events.send(sent, hook.event or "install")


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return hooklib.as_dict(json.load(f))
    except (OSError, ValueError):
        return {}


def _save(path, state):
    """Through a new file: never written through a link planted at the path."""
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, path)
        return True
    except OSError:
        log("health: error: could not save its state")
        if tmp:  # a full disk would leave one behind at every turn
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


if __name__ == "__main__":
    hooklib.run(main)
