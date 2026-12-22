"""The plugin's own health, as LinearB custom metrics, so a machine that's installed but failing isn't silent. Stdlib only.

One metric, agentic_advisor.health, its kind in a tag:
  install    the first report of a new plugin version on this machine (Kiro's install.sh sends it at once)
  heartbeat  the first report of the day, with the settings this machine uses
  error      a stage that failed and why (hooklib.note), sent at the end of the turn it happened in; the same stage
             and reason at most once an hour, its value how many times it happened since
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


def due(now_ms, today, folder):
    """[(tags, value)] due now, recorded as sent: under the queue's lock, so overlapping reports send each once."""
    queue, state_path = (os.path.join(folder, f"health.{SOURCE}.{n}") for n in ("errors", "json"))
    for path in (queue, state_path):
        if os.path.lexists(path) and not hooklib.is_own_file(path):
            return []
    with open(queue, "a+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        noted = f.read().split("\n")
        f.truncate(0)
        state = _load(state_path)
        found = []
        if state.get("version") != version():
            found.append(({"kind": "install", "from_version": state.get("version") or ""}, 1))
            state["version"] = version()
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
        _save(state_path, state)
    return found


def settings():
    shown = {True: "on", False: "off"}
    return {
        "observability": shown[org_settings.observability()],
        "effort_optimization": shown[org_settings.effort_optimization()],
        "org_settings": "none" if org_settings.saved("observability") is None else "saved",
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
    url = hooklib.repo_url(hook.folder)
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
    try:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, path)
    except OSError:
        log("health: error: could not save its state")


if __name__ == "__main__":
    hooklib.run(main)
