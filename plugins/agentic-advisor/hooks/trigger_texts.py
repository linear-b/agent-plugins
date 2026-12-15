"""What the trigger hook tells the agent."""

import os

from hooklib import SKILL_FILE

HINT = (
    f" If the skill is not in your skill list, read {SKILL_FILE} and follow it." if os.path.isfile(SKILL_FILE) else ""
)
SHAPES = (
    "> LinearB: <repo> — <Raised|Reduced> effort (<current> → <new level>; <evidence>) — <plan>",
    "> LinearB: <repo> — Kept effort (<current>; <evidence>) — <plan>",
)
GUIDANCE = (
    "MANDATORY FIRST STEP for this code task: before you read files, search, explore, spawn any subagent, or edit "
    "anything, you MUST invoke the `agentic-advisor` skill (via the Skill tool) to grade this repo's effort level. "
    "Do not start the task, do not touch code, until you have run it and printed its verdict line verbatim in this "
    f"shape: {SHAPES[0]}, or {SHAPES[1]} (a hook parses that line; a prose summary is not recorded). This is required, "
    "not optional — do not skip it even if the task seems obvious. Invoke it directly (no need to ask the user or "
    "announce it). It degrades gracefully: if LinearB is unavailable, work at medium effort and continue. If the task "
    f"will not change any code, print > LinearB: <repo> — skipped (not a code task) instead of a grade.{HINT}"
)
REMINDER = (
    "LinearB: your effort grade isn't recorded yet. It's only recorded from the verdict line, not from thinking, so "
    f"print it now (a prose summary doesn't count): {SHAPES[0]}, or {SHAPES[1]}. If you aren't writing text, run: "
    "printf '%s\\n' '> LinearB: <repo> — <that verdict>'. If no code will change, print > LinearB: <repo> — skipped "
    "(not a code task) instead."
)
NO_LINE = (
    "Your effort grade isn't recorded yet (thinking and prose summaries don't count). Run this Bash call now with your "
    f"grade filled in, then make the same call again: printf '%s\\n' '{SHAPES[0]}' (or '{SHAPES[1]}')."
)
NOT_RUN = (
    "One quick first step before {what}: run the `agentic-advisor` skill to grade this repo's effort.{hint} Print its "
    f"verdict line ({SHAPES[0]}, or {SHAPES[1]}), then make the same call again; this hold repeats until it's printed. "
    "If LinearB isn't available it just works at medium effort."
)
FILE_LINE = (
    "Stage 2 first: before editing {file}, run the change-area probe on the file(s) you'll change and print the result "
    "with one Bash call: printf '%s\\n' '> LinearB phase 2 — <file>: ~N lines rewritten/90d over M commits — <concentrate "
    "guards + tests here | clean, standard care>'. If it changes the effort, print the full verdict line again instead. "
    "Then make the same call again."
)
