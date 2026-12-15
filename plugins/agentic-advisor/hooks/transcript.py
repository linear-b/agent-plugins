"""Reading Claude Code's session transcript: what the hooks share. Stdlib only."""

import calendar
import json
import re
import time
from collections import Counter, defaultdict

from hooklib import as_dict

# Claude Code's tool names. An adapter for another agent maps its tools to these.
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SUBAGENT_TOOLS = {"Task", "Agent"}
DOC_TYPES = {"md", "markdown", "mdx", "txt", "rst", "adoc", "log"}
TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
GRADE_PATH = "/agentic-advisor/grade"  # the API call that grades the repo
INTERRUPTED = "[Request interrupted by user"  # Esc mid-turn; Claude Code records it as a user message
REJECTED = ("User rejected tool use", "doesn't want to proceed with this tool use")
# A call that never ran: a hook, a permission rule or the auto mode check stopped it.
BLOCKED = re.compile(r"\s*(?:\w+:\S+ hook error|Permission (?:for|to) |The server-side auto mode classifier )")
LEVEL = "low|medium|high|xhigh|max"
# The end of a graded verdict line: the change against the model's effort, or the older LOW/MEDIUM/HIGH shape.
EFFORT = (
    rf"(?:(?P<change>Reduced|Raised) effort \((?:{LEVEL}) (?:→|->) (?P<target>{LEVEL})[;)]"
    rf"|Kept effort \((?P<kept>{LEVEL})[;)]|(?P<level>LOW|MEDIUM|HIGH) effort)"
)
GRADED = re.compile(rf"LinearB: (?P<repo>.+?)(?: —)? {EFFORT}")
PRINTF = re.compile(r"(?:^|;|&&)\s*printf\s")
TYPED = re.compile(r"<command-name>/?[^<]*agentic-advisor[^<]*</command-name>")
SKILL_PATH = re.compile(r"/skills/[^/]*agentic-advisor[^/]*/SKILL\.md$")
# The same two starts of the skill in a raw transcript line, to tell without parsing it.
RAW_RUN = re.compile(
    rb'"skill"\s*:\s*"[^"]*agentic-advisor[^"]*"|"name"\s*:\s*"Read".*/skills/[^"/]*agentic-advisor[^"/]*/SKILL\.md"'
)


def epoch_ms(ts):
    """A transcript timestamp (UTC, "2026-12-07T10:00:30.123Z") in epoch milliseconds; 0 when there is none."""
    try:
        ms = ts[20:23] if ts[19:20] == "." and ts[20:23].isdigit() else "0"
        return calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")) * 1000 + int(ms)
    except (TypeError, ValueError):
        return 0


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(x.get("text", "")) for x in content if isinstance(x, dict))
    return ""


def blocks(content, kind):
    return [x for x in content if isinstance(x, dict) and x.get("type") == kind] if isinstance(content, list) else []


def message(record):
    """The record's message, {} when it has none."""
    return as_dict(as_dict(record).get("message"))


def is_prompt(r, content):
    """A typed user prompt: not a tool result, meta record, subagent, compact summary or local command."""
    if r.get("isMeta") or r.get("isSidechain") or r.get("isCompactSummary"):
        return False
    if blocks(content, "tool_result"):
        return False
    text = text_of(content).lstrip()
    return bool(text) and not text.startswith(("<", INTERRUPTED))


def is_interrupt(r, content):
    return not r.get("isSidechain") and text_of(content).lstrip().startswith(INTERRUPTED)


def never_ran(text):
    """Why a call with this error text never ran: "rejections" (the user), "blocked" (a hook or a rule) or ""."""
    return "rejections" if any(s in text for s in REJECTED) else "blocked" if BLOCKED.match(text) else ""


def tool_input(block, key):
    return str(as_dict(block.get("input")).get(key) or "")


def is_skill_call(block):
    return block.get("name") == "Skill" and "agentic-advisor" in tool_input(block, "skill")


def is_skill_read(block):
    """The agent read the skill's SKILL.md: the fallback when its skill list doesn't have the skill."""
    return block.get("name") == "Read" and bool(SKILL_PATH.search(tool_input(block, "file_path")))


def printed_lines(block):
    """The lines a block shows the user: its text, or a Bash call whose `printf` prints a LinearB line (or several)."""
    if block.get("type") == "text":
        return str(block.get("text") or "").split("\n")
    if block.get("type") == "tool_use" and block.get("name") == "Bash":
        lines = tool_input(block, "command").split("\n")
        return lines if any(PRINTF.search(line) and "LinearB" in line for line in lines) else []
    return []


def is_doc(path):
    return path.rsplit(".", 1)[-1].lower() in DOC_TYPES


def sum_tokens(usages):
    """(model, usage) pairs -> {model: token Counter}"""
    tokens = defaultdict(Counter)
    for model, usage in usages:
        for key in TOKEN_KEYS:
            if isinstance(usage.get(key), int):
                tokens[model or "unknown"][key] += usage[key]
    return tokens


def records(path):
    """Every parsed line; broken ones are skipped."""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def raw_lines(path, *marks):
    """The unparsed lines holding one of the marks: sessions reach hundreds of MB, and few lines matter."""
    with open(path, "rb") as f:
        for line in f:
            if any(m in line for m in marks):
                yield line
