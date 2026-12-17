"""What each turn did: time, replies, tokens and tool calls, read from the transcript. Stdlib only."""

import re
from collections import Counter, defaultdict

from transcript import (
    SUBAGENT_TOOLS,
    TOKEN_KEYS,
    blocks,
    epoch_ms,
    is_interrupt,
    is_prompt,
    message,
    never_ran,
    text_of,
    tool_input,
)

BUILT_IN = re.compile(r"[A-Za-z]{1,40}")  # a tool of Claude Code itself; MCP tools are mcp__<server>__<tool>
NAME_JUNK = re.compile(r"[^\w.:@/-]+")
# name, /name, plugin:name or folder/path:name. The model writes it, so a path or prompt text there is never sent.
SKILL_NAME = re.compile(r"(?:/|[\w.-]+(?:/[\w.-]+)*:)?[\w.-]+(?::[\w.-]+)*")
# Claude Code logs a typed skill or custom command this way; its own commands (/model) start with <command-name>.
TYPED_SKILL = re.compile(
    r"\s*<command-message>[^<]*</command-message>\s*<command-name>/(?!mcp__)([^<]+)</command-name>"
)
CALL_COUNTS = ("calls", "failures", "rejections", "blocked")
MAX_GAP_S = 300  # a longer pause between records is idle time, not activity


class Turn:
    """What one turn did in this window. A turn can span reports; each part is counted once, so parts add up."""

    def __init__(self):
        self.counts = Counter()
        self.tools = defaultdict(Counter)  # tool name -> calls, failures, rejections, blocked
        self.tool_ms = {}  # tool name -> its first call
        self.usage = {}  # message id -> (model, usage)
        self.context_tokens = 0
        self.seen_ms = 0  # its first record of any kind, subagents and late results included
        self.first_ms = self.last_ms = 0
        self.part_ms = 0  # this report's first record on the clock: the event's time, never the one before it
        self.worked = False  # the agent replied: from here on, pauses belong to the turn

    def add_time(self, ms, by_agent, is_message):
        """Add one main-session record, at time `ms`, to the turn's clock.

        The clock starts at the user's last message before the agent's first reply, so idle time before it is left out.
        Active time is the sum of the gaps between records, without gaps over MAX_GAP_S (waiting, not work).
        Example: prompt 10:00:00, reply 10:00:10, next record 10:15:10 -> 10s active, 15m10s from first to last.

        by_agent: the record is the agent's. is_message: it's the user's own message, not a tool result.
        """
        if not self.first_ms or (is_message and not self.worked):
            self.first_ms = self.last_ms = self.part_ms = ms  # only the last message before the reply starts the clock
        gap, self.last_ms = ms - self.last_ms, max(self.last_ms, ms)
        if 0 < gap <= MAX_GAP_S * 1000:
            self.counts["active_ms"] += gap
        self.worked = self.worked or by_agent

    def resume(self, clock, ms, is_message):
        """Continue the clock a report stopped in this turn, but not at the user's own message: until then the agent
        was done, not waiting."""
        if clock and not self.first_ms and not is_message:
            self.first_ms = self.last_ms = clock["last_ms"]
            self.part_ms, self.worked = ms, clock["worked"]


def tool_name(name, skill=""):
    """Built-in tools by name, MCP tools as mcp_<server>, skills as Skill:<skill>."""
    name, skill = str(name or ""), skill.strip()
    if name.startswith("mcp__"):
        return "mcp_" + (NAME_JUNK.sub("_", name.split("__")[1])[:100] or "other")
    if name == "Skill" and len(skill) <= 100 and SKILL_NAME.fullmatch(skill):
        return "Skill:" + skill.lstrip("/")
    return name if BUILT_IN.fullmatch(name) else "other"


def collect_turns(records, turn=0, carried=None):
    """Parsed transcript records -> {turn number: Turn}. `turn` is the session's turn before these records.
    `carried` is kept between reports and updated in place, so late records still count for their own turn:
    pending: tool_use id -> [turn, tool]; starts: [time, turn] per prompt; replies: message id -> [turn, usage].
    clocks: turn (as text, for JSON) -> its last main-session record's time and whether the agent had replied.
    A streamed reply repeats its usage, so only what it added since the last report counts."""
    turns = defaultdict(Turn)
    carried = {} if carried is None else carried
    pending, replies = carried.setdefault("pending", {}), carried.setdefault("replies", {})
    starts, clocks = carried.setdefault("starts", [[0, turn]]), carried.setdefault("clocks", {})
    reported = {id_: usage for id_, (_, usage) in replies.items()}
    for r in records:
        if not isinstance(r, dict) or r.get("isCompactSummary"):  # its timestamp is older than the turn it lands in
            continue
        ms, side, kind = epoch_ms(r.get("timestamp")), bool(r.get("isSidechain")), r.get("type")
        msg = message(r)
        content, id_ = msg.get("content"), msg.get("id")
        if kind == "user" and is_prompt(r, content):
            turn += 1
            starts.append([ms, turn])
            turns[turn].counts["prompts"] += 1
        # Subagent records come after the main session's, so their turn is found by time.
        n = next((t for start, t in reversed(starts) if start <= ms), starts[0][1]) if side else turn
        if kind == "system" and r.get("subtype") == "compact_boundary" and not side:
            turns[n].counts["compactions"] += 1
        if kind not in ("user", "assistant"):
            continue
        if kind == "assistant" and id_ in replies:
            n = replies[id_][0]  # still the reply that began in that turn
        t, results = turns[n], blocks(content, "tool_result")
        t.seen_ms = t.seen_ms or ms
        if not side and ms:
            is_message = kind == "user" and not results
            t.resume(clocks.get(str(n)), ms, is_message)
            t.add_time(ms, by_agent=kind == "assistant", is_message=is_message)
            clocks[str(n)] = {"last_ms": t.last_ms, "worked": t.worked}
        if kind == "user":
            t.counts["interrupts"] += is_interrupt(r, content)
            typed = not side and not r.get("isMeta") and TYPED_SKILL.match(text_of(content))
            if typed:
                tool = tool_name("Skill", typed[1])
                t.tools[tool].update(calls=1, typed=1)
                t.tool_ms.setdefault(tool, ms)
            for x in results:
                called_in, tool = pending.pop(x.get("tool_use_id"), None) or (None, "")
                if tool and x.get("is_error"):
                    caller = turns[called_in]
                    caller.seen_ms = caller.seen_ms or ms
                    caller.tools[tool][never_ran(text_of(x.get("content"))) or "failures"] += 1
            continue
        usage, model = msg.get("usage"), msg.get("model") or ""
        if id_ and isinstance(usage, dict) and model != "<synthetic>":
            counts = {k: usage[k] for k in TOKEN_KEYS if isinstance(usage.get(k), int)}
            before = reported.get(id_, {})
            t.usage[id_] = (model, {k: v - before.get(k, 0) for k, v in counts.items()})
            replies[id_] = [n, counts]
            if not side:
                t.context_tokens = max(t.context_tokens, sum(counts.values()) - counts.get("output_tokens", 0))
        for x in blocks(content, "tool_use"):
            tool = tool_name(x.get("name"), tool_input(x, "skill"))
            t.tools[tool]["calls"] += 1
            t.tool_ms.setdefault(tool, ms)
            t.counts["subagents"] += x.get("name") in SUBAGENT_TOOLS
            pending[x.get("id")] = [n, tool]
    return turns
