# Agentic Advisor telemetry: field reference

Everything here goes only to your own LinearB org, the one your `LINEARB_API_TOKEN` belongs to: to your LinearB API, and on Kiro with coding telemetry on also to LinearB's collector (`otlp.linearb.io`). Never code, file contents, diffs or prompts. Turn it all off with `LINEARB_TELEMETRY=0`. Overview: [plugin README](../../plugins/agentic-advisor#usage-telemetry-on-by-default).

## Effort events (on by default)

Custom metric `agentic_advisor.effort_decision`, `source: claude-code` (or `kiro`, `copilot`).

**What it reports** — effort events, of two kinds distinguished by `tags.phase`:

| event | when | `value` | token tag |
| --- | --- | --- | --- |
| **decision** (`phase=decision`) | on `Stop`, right after the verdict (or at `SessionEnd`, tagged `backfill: session_end`, if that turn was interrupted) — once per repo + effort level per session | `1` / `2` / `3` = LOW / MEDIUM / HIGH | `grading_tokens` — output tokens spent producing the verdict |
| **tokens** (`phase=tokens`) | on `SessionEnd`, best-effort | `0` (not a grade — exclude from grade aggregates) | `coding_tokens` — output tokens spent on the work after the verdict |

Count adoption and grades from **`phase=decision`** rows; use **`phase=tokens`** rows only for the coding-token measurement. (If you opt into the `LINEARB_BASELINE_HOLDOUT_PCT` experiment, held-out sessions also send a `value=0`, `label=baseline` event with `coding_tokens`; it's off by default.)

Fields on both events:

| field | value |
| --- | --- |
| `entity.contributor_email` | on Kiro, the signed-in Kiro account (`kiro-cli whoami`), else `git config user.email`; on Copilot, `git config user.email`; on Claude Code, `git config user.email`, else the Claude Code account you're signed in with (`~/.claude.json`); in a Claude Code cloud session, where git's email is always `noreply@anthropic.com`, the signed-in account's email; resolves to a contributor |
| `tags.identity_source` | where that email came from: `git`, `claude_account`, `kiro_account` (Kiro's signed-in account, from `kiro-cli whoami`, which Kiro tries before git), or `none` |
| `entity.repo_url` | your git remote → resolves to a repository |
| `tags.effort_level`, `tags.repo` | the verdict's level (`LOW`/`MEDIUM`/`HIGH`) and repo name |
| `tags.branch`, `tags.ticket` | current git branch (join key to the PR later opened from it) and a Jira-style key parsed from it |
| `tags.session_name`, `tags.model` | session title + model, for grouping |
| `tags.plugin_version` | the plugin version that produced the event |
| `tags.session_id`, `tags.event_uuid` | the session, and a unique id per event |

Decision events also carry `tags.turn` (the number of the prompt in the session), `tags.decision_id` (the grade call behind the verdict), `tags.evidence` (the verdict's evidence snippet), `tags.grading_duration_s`, and `tags.actual_effort` (the session's reasoning-effort setting, when the agent exposes it).

Two more events say how the skill was used. They carry the same contributor, repo, branch and version fields, and `value` is always `1`:

| metric | when | tags |
| --- | --- | --- |
| **`agentic_advisor.skill_usage`** | once per run of the skill, also without a grade | `skill`, `turn`, `session_id`, `decision_id`, `started_by` (`model` or `user`), `outcome` (`graded`, `skipped` or `no_verdict`) |
| **`agentic_advisor.advisor_context`** | once per grade call | `turn`, `session_id`, `status` (`received` or `unavailable`), `decision_id`, `grade`, `evidence` (LinearB's answer), `error` (such as `http_401` or `no_response`) |

## Health (on by default)

Custom metric `agentic_advisor.health`, sent at the end of a turn (`Stop` or `SessionEnd`), with the contributor, repo and version fields above. `tags.kind` says which:

| kind | when | `value` | tags |
| --- | --- | --- | --- |
| `install` | the first report of a plugin version this machine never reported; Kiro's `install.sh` sends it at once, without a repo | `1` | `from_version` (the last version it reported, empty before 1.16.0) |
| `heartbeat` | the first report of each UTC day | `1` | — |
| `error` | the end of the turn a stage failed in (on Claude Code a failed `send` or `grade`, and on Copilot a failed `send`, at the next report: they are found after the turn); the same `stage` and `reason` at most once an hour | times it failed since the last one | `stage` (`settings`, `grade`, `send`, `otlp`, `kiro_session`, `copilot_session`, `crash`), `reason` (`http_401`, `curl_28`, an error type, or `TypeError@report.py:42` for a crash) |

All three carry `observability` and `effort_optimization` (`on`/`off`, what this machine uses) and `org_settings` (`saved` or `none`). A key that LinearB refuses can't report itself: that machine shows an `install` and then no `heartbeat`.

## Coding activity (coding telemetry on)

Custom metric `agentic_advisor.coding_activity`, sent at every `Stop` and at `SessionEnd`: one event per repo touched, `value` = lines the agent added.

| tag | meaning |
| --- | --- |
| `lines_added_total` | all lines the agent added (Edit / Write plus shell); the same number as `value` |
| `ai_lines_added`, `ai_lines_deleted` | lines written and removed by Edit / Write |
| `shell_lines_added`, `shell_lines_deleted` | lines changed by shell commands (git checkout, stash, merge and the like don't count) |
| `edits_proposed`, `edits_applied`, `edits_rejected`, `edits_user_modified` | edit calls, and how many were applied, rejected by you, or changed by you before applying |
| `files_touched`, `file_types` | number of files, and a count of files per extension such as `py:3,ts:1` |
| `commits`, `prs` | commits and pull requests the agent created |
| `committed_lines_added`, `committed_lines_deleted` | lines in those commits, from `git`. They cover what the rows above can't see, such as files a script wrote in another worktree. They overlap with the rows above and include anything else in the commit, such as lockfiles or your own edits, so don't add them up. A commit run in the background counts without its lines |
| `turns`, `tool_calls`, `subagents`, `active_time_s` | session activity (idle gaps over 5 minutes don't count) |
| `turns_steered`, `interrupts`, `tool_rejections`, `session_id` | steering: prompts you stopped (Esc) or tool calls you turned down; `turns_steered` counts each task once |
| `tokens_input`, `tokens_output`, `tokens_cache_read`, `tokens_cache_creation`, `model`, `model_breakdown` | token use per model (not on Kiro, nor on a Copilot CLI too old to log each call's tokens) |
| `branch`, `ticket`, `effort`, `plugin_version`, `identity_source`, `event_uuid` | context, as on the effort events |

Every count is on every event, `0` when there was none. Session-wide counts (activity and tokens) go on one repo per report and are `0` on the others, so sums never double-count. **Counts only**: no file paths, code, diffs or prompts are sent; the repo and contributor are identified as on the effort events. It goes only to your own LinearB org, like the rest of the reporting, and `LINEARB_TELEMETRY=0` turns it off.

The same mode sends two events about each turn (a prompt and the work that follows it), at most the 10 latest turns per report. A turn still running at a report continues in the next one, so add up its events by `session_id` and `turn`:

| metric | `value` | tags |
| --- | --- | --- |
| **`agentic_advisor.turn`** | active seconds | `turn`, `prompts`, `interrupts`, `subagents`, `compactions`, `context_tokens`, `active_time_s`, `duration_s` (with idle gaps), `tool_calls`, `tool_failures`, `tool_rejections` (by you), `tool_blocked` (by a hook or permission rule), and the token and model tags above |
| **`agentic_advisor.tool_usage`** | calls of one tool in one turn | `turn`, `tool_name`, `skill_name`, `typed`, `calls`, `failures`, `rejections`, `blocked` |

Both also carry `session_id`, `tool` and the context tags. `tool_name` is a built-in tool's name, or `mcp_` and the MCP server's name (`mcp_github`). Skill calls have `tool_name` = `Skill` and the skill's name in `skill_name`. In Claude Code and Copilot, skills and custom commands you start by typing `/name` count too: `typed` says how many of the `calls` those were, and they aren't in the turn's `tool_calls`. **These are the real names**, including those of your own skills and MCP servers.
