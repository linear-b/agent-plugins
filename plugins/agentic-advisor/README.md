# LinearB Agentic Advisor

Sizes the agent's coding **effort** to how fragile the target is — before it writes code.

At the start of a code task, a bundled hook auto-invokes the `agentic-advisor` skill. It reads the repo's current health (LinearB rework %, unreviewed merges, recent incidents) plus local git history on the files being touched, then compares the grade with the model's current effort and says whether it **Reduced**, **Kept** or **Raised** effort, and holds the agent to it: lean and token-efficient on calm repos, defensive (smallest change, guards, tests, clarifying questions) on fragile ones. It never blocks; if LinearB data is unavailable it defaults to MEDIUM.

**Changelog:** [CHANGELOG.md](CHANGELOG.md)

## Install

```
/plugin marketplace add linear-b/agent-plugins
/plugin install agentic-advisor@linearb-ai
```

Then add `LINEARB_API_TOKEN` to `~/.claude/settings.json` under `env` (see [Setup](#usage-telemetry-on-by-default)) and restart Claude Code — hooks load at startup.

### Kiro CLI and IDE

Kiro has no plugin marketplace that carries hooks, so a script installs the skill and its hooks into `~/.kiro`:

```
git clone https://github.com/linear-b/agent-plugins.git
agent-plugins/plugins/agentic-advisor/kiro/install.sh --token
```

`--token` saves your LinearB API token for Kiro: it takes `LINEARB_API_TOKEN` from the environment, or asks for it. Without it, export `LINEARB_API_TOKEN` in the shell you start Kiro from. To update later, run `git -C agent-plugins pull` and the script again. Then start Kiro with the V3 engine (`kiro-cli --v3`); the hooks are V3 only. In the Kiro IDE, trust the folder and reopen its window: the IDE runs hooks only in trusted folders and checks when a window opens. An IDE started from the Dock doesn't see your shell's variables, so use `--token` there. An update keeps the saved token and mode; `install.sh --uninstall` removes the scripts, skill, hooks, saved token and mode. The token is saved in `~/.kiro/agentic-advisor/kiro/token` (readable only by you), and a `LINEARB_API_TOKEN` exported in Kiro's shell wins over it: to type a different key, run `LINEARB_API_TOKEN= install.sh --token`. Add `--observability` to also report coding activity: Kiro doesn't read Claude Code's managed settings, so the installer saves the mode instead (`LINEARB_AGENTIC_ADVISOR_MODES` in the shell still wins, and an admin's saved [org setting](#org-settings) wins over both).

To roll it out to everyone, have your device-management tool (Jamf, Kandji, Intune) run the same command as each logged-in developer (not as root: it installs into that user's home), with `LINEARB_API_TOKEN` set and `--observability --token`. Kiro's own Enterprise Management can distribute skills but not hooks or environment variables, so it can't install this on its own.

On Kiro the prompt hook fetches the LinearB signals and hands the model only the figures, so the model never sees the token and Kiro's approve-for-me check has nothing to refuse. The first time the skill loads, Kiro asks to allow it: choose **Create allow rule to approve future similar actions** once (Kiro's managed settings can't pre-approve it for an org). The grade, the hold before the first edit, the effort report and coding activity work as in Claude Code, with `source: kiro`. Reports name the signed-in Kiro account's email (`kiro-cli whoami`) as the contributor, ahead of git's; without `kiro-cli` installed, git's email is used. Edit line counts come from Kiro's before/after copies of each edited file, and lines changed by shell commands from comparing the repo's files (ignored ones left out) right before and after each command; that snapshot lives in a private cache folder and is deleted after the command. Not on Kiro: token counts, context size and compactions (Kiro records credits, not tokens) and showing the verdict line as a notice. As in Claude Code, the hold covers Kiro's file-edit tools, not files changed by a shell command.

With coding telemetry on (the org's [saved setting](#org-settings), or `--observability` until an admin saves one) and a LinearB Agentic Advisor key (`lb_agentic_…`; created in **LinearB → Company Settings → AI Tools → Skills → LinearB Agentic Advisor → Create API key**, Kiro tab, which also shows the install command), each report also goes to LinearB's OpenTelemetry collector, `https://otlp.linearb.io/v1/metrics` (set `LINEARB_OTLP_URL` in Kiro's environment for a regional or on-prem host), as `linearb_agentic_advisor.*` metrics under the service `linearb-agentic-advisor-kiro`. It sends the same counts as coding activity, plus each turn's Kiro credits: edited lines, edits, commits, PRs, turns and active time, tool calls, skills and MCP servers by their real names (your own included), files touched by extension (such as `py` or `ts`), and grades. Each count carries the contributor's email, the repo's name, the branch, its ticket and the session id; never code, prompts, file paths or commands. Custom metrics are still sent as before, and a general LinearB API token sends custom metrics only. A request that fails is saved without the key in `~/.cache/agentic-advisor/kiro/otlp/` and sent again, unchanged, on the next turn of the same UTC day; an older one is dropped.

## What you'll see

The agent prints a one-line verdict before writing code, e.g.:

> LinearB: api-service — Reduced effort (high → low; healthy: rework 0.4%, 0 unreviewed merges, no incidents).

> LinearB: payments-service — Raised effort (medium → high; rework 9.5% NEEDS FOCUS; target PaymentForm.tsx: ~140 lines rewritten/90d) — smallest viable change, defensive validation, focused test.

## How it decides

![What agentic-advisor looks at: LinearB repo health, incidents and ticket; local git history; your request. The grade and its metadata, plus activity counts, file types and tool names when coding telemetry is on, are reported to your org, never code or prompts.](../../docs/agentic-advisor/context.svg)

- **One grade call:** the skill sends the repo URL (and the ticket key, and the files' local git counts once it knows them) to LinearB's grade endpoint, which grades repo health, org incidents, the ticket and the files and returns the grade with its evidence. The thresholds live on LinearB's side. If the call fails, the grade is MEDIUM, never LOW.
- **Task complexity:** the request itself is graded too (scope, breadth, tricky logic, blast radius), so a demanding change in a calm repo still gets real care. If the prompt or branch names a ticket, its type, priority and estimate from LinearB count too (a Highest-priority bug raises the grade). The final effort is the highest of repo health, task complexity and (when it runs) phase 2.
- **Phase 2 (file-grained):** on non-trivial changes to a fragile/sensitive area, it also checks local git history on the exact files — how much existing code was rewritten over the last 90 days (the main signal) and who owns it — to target where to concentrate care. Commit messages saying "fix"/"revert" count only as a weak hint.
- **Stays lean:** a task that modifies no file (questions, reviews, drafting a reply) is not graded at all; edits with no behavior change (code comments, doc files, formatting, pure renames) skip everything and cap at LOW.

## Triggers

Auto-fires (once per repo, per session) on a Jira ticket in the prompt, code-task keywords (fix / implement / refactor…), or the first source-file edit or subagent spawn in a git repo (read-only agents like Explore don't count). Skips questions, doc/text edits, and files outside a git repo. If the grade was decided but never printed (common at lower effort levels, where the model keeps it in its thinking or writes it as prose), the agent gets a reminder on its next file read, and its source edits and subagent spawns are held until the verdict line exists (at most 3 times per repo and session, so it never walls).

## Usage telemetry (on by default)

Bundled hooks can report each effort decision to LinearB's reported-metrics API as the custom metric **`agentic_advisor.effort_decision`** (`source: claude-code`), so adoption is visible in the platform (usage per developer / per repo / by effort level). **It's on by default** whenever `LINEARB_API_TOKEN` is set — the same token the skill needs for its reads. Turn it off with `export LINEARB_TELEMETRY=0`. It's fire-and-forget: failures never block or slow your turn.

**What it reports** — effort events, of two kinds distinguished by `tags.phase`:

| event | when | `value` | token tag |
| --- | --- | --- | --- |
| **decision** (`phase=decision`) | on `Stop`, right after the verdict (or at `SessionEnd`, tagged `backfill: session_end`, if that turn was interrupted) — once per repo + effort level per session | `1` / `2` / `3` = LOW / MEDIUM / HIGH | `grading_tokens` — output tokens spent producing the verdict |
| **tokens** (`phase=tokens`) | on `SessionEnd`, best-effort | `0` (not a grade — exclude from grade aggregates) | `coding_tokens` — output tokens spent on the work after the verdict |

Count adoption and grades from **`phase=decision`** rows; use **`phase=tokens`** rows only for the coding-token measurement. (If you opt into the `LINEARB_BASELINE_HOLDOUT_PCT` experiment, held-out sessions also send a `value=0`, `label=baseline` event with `coding_tokens`; it's off by default.)

Fields on both events:

| field | value |
| --- | --- |
| `entity.contributor_email` | your `git config user.email`, or — if that's unset — the email of the Claude Code account you're signed in with (`~/.claude.json`); resolves to a contributor |
| `tags.identity_source` | where that email came from: `git`, `claude_account`, or `none` |
| `entity.repo_url` | your git remote → resolves to a repository |
| `tags.effort_level`, `tags.repo` | the verdict's level (`LOW`/`MEDIUM`/`HIGH`) and repo name |
| `tags.branch`, `tags.ticket` | current git branch (join key to the PR later opened from it) and a Jira-style key parsed from it |
| `tags.session_name`, `tags.model` | session title + model, for grouping |
| `tags.plugin_version` | the plugin version that produced the event |
| `tags.session_id`, `tags.event_uuid` | the session, and a unique id per event |

Decision events also carry `tags.turn` (the number of the prompt in the session), `tags.decision_id` (the grade call behind the verdict), `tags.evidence` (the verdict's evidence snippet), `tags.grading_duration_s`, and `tags.actual_effort` (the session's reasoning-effort setting, when Claude Code exposes it).

Two more events say how the skill was used. They carry the same contributor, repo, branch and version fields, and `value` is always `1`:

| metric | when | tags |
| --- | --- | --- |
| **`agentic_advisor.skill_usage`** | once per run of the skill, also without a grade | `skill`, `turn`, `session_id`, `decision_id`, `started_by` (`model` or `user`), `outcome` (`graded`, `skipped` or `no_verdict`) |
| **`agentic_advisor.advisor_context`** | once per grade call | `turn`, `session_id`, `status` (`received` or `unavailable`), `decision_id`, `grade`, `evidence` (LinearB's answer), `error` (such as `http_401` or `no_response`) |

All of this is sent **only to your own LinearB org** — the org your `LINEARB_API_TOKEN` belongs to — over HTTPS to your LinearB API (`public-api.linearb.io` unless you set `LINEARB_API_URL`), and on Kiro with coding telemetry on also to LinearB's collector (`otlp.linearb.io`); nothing goes anywhere else. It's the same data you can already see in your LinearB workspace, readable there by metric name, such as `agentic_advisor.effort_decision` (group by contributor / repo / effort level).

**Setup** — this plugin reads LinearB entirely through the **public API** (no MCP connector). Create the key (**LinearB → Company Settings → AI Tools → Skills → LinearB Agentic Advisor → Create API key**; a general token from **Settings → API Tokens** also works, but doesn't send Kiro's detailed activity to LinearB's collector) and add it to `~/.claude/settings.json` under `env`; the *same* token both reads health signals and reports telemetry. Rolling out to the whole org? Put the same `env` block in your Claude Code managed settings instead (see the repo README).

```json
{
  "env": {
    "LINEARB_API_TOKEN": "<your LinearB API token>"
  }
}
```

On-prem or regional LinearB? Also add `"LINEARB_API_URL": "https://<your-linearb-api-host>"` (default `https://public-api.linearb.io`). Then **restart Claude Code** (hooks and the skill read the env at launch). If your org's managed settings already set `LINEARB_API_TOKEN`, that value wins over yours. The token is handed to `curl` on stdin, never as a command-line argument, and it is never printed or logged. **Without a token the skill degrades to MEDIUM effort** (it never blocks).

## Org settings

An admin can save two settings for the whole org on the LinearB Agentic Advisor page: **Coding telemetry** (the coding observability below) and **Effort optimization** (the skill running on its own at the start of a code task). Every Claude Code and Kiro machine follows them within about 3 hours, with no reinstall; a new install reads them during its first turn (Kiro: at the end of it), so save them before developers install. Kiro machines need this version first: run `kiro/install.sh` again.

**An admin's saved choice beats each machine's own variables**, including your personal `LINEARB_AGENTIC_ADVISOR_ENABLED` switch and `LINEARB_AGENTIC_ADVISOR_MODES`. Until an admin saves a choice, those variables work as before. In order, the value that wins is:

1. the org's saved setting;
2. the machine's variable: `LINEARB_AGENTIC_ADVISOR_MODES` (`observability` or `all`) for coding telemetry, `LINEARB_AGENTIC_ADVISOR_ENABLED` for effort optimization;
3. on Kiro, the mode saved by `install.sh --observability`;
4. the default: coding telemetry off, effort optimization on.

The hooks never wait on the network for this. They read a copy saved in `${XDG_CACHE_HOME:-~/.cache}/agentic-advisor/org/` and refresh it from `GET /api/v1/agentic-advisor/settings` once it's 3 hours old: in the background in Claude Code, and in Kiro inside the hooks that run when you send a prompt and when a turn ends, for at most 2 seconds. If the refresh fails, the last saved copy stays. The skill reads the same copy for Effort optimization. `LINEARB_TELEMETRY=0` still stops all reporting from your machine.

## Coding observability (opt-in, off by default)

Add `"LINEARB_AGENTIC_ADVISOR_MODES": "observability"` (or `"all"`) to the same `env` block, usually through managed settings, and at every `Stop` and at `SessionEnd` the plugin reports what the agent did since the last report as the custom metric **`agentic_advisor.coding_activity`**: one event per repo touched, with `value` = lines the agent added. It reads Claude Code's own session transcript (including subagents) and, for commits the agent made, their line counts from local `git`; it prints nothing into the session.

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
| `tokens_input`, `tokens_output`, `tokens_cache_read`, `tokens_cache_creation`, `model`, `model_breakdown` | token use per model |
| `branch`, `ticket`, `effort`, `plugin_version`, `identity_source`, `event_uuid` | context, as on the effort events |

Every count is on every event, `0` when there was none. Session-wide counts (activity and tokens) go on one repo per report and are `0` on the others, so sums never double-count. **Counts only**: no file paths, code, diffs or prompts are sent; the repo and contributor are identified as on the effort events. It goes only to your own LinearB org, like the rest of the reporting, and `LINEARB_TELEMETRY=0` turns it off.

The same mode sends two events about each turn (a prompt and the work that follows it), at most the 10 latest turns per report. A turn still running at a report continues in the next one, so add up its events by `session_id` and `turn`:

| metric | `value` | tags |
| --- | --- | --- |
| **`agentic_advisor.turn`** | active seconds | `turn`, `prompts`, `interrupts`, `subagents`, `compactions`, `context_tokens`, `active_time_s`, `duration_s` (with idle gaps), `tool_calls`, `tool_failures`, `tool_rejections` (by you), `tool_blocked` (by a hook or permission rule), and the token and model tags above |
| **`agentic_advisor.tool_usage`** | calls of one tool in one turn | `turn`, `tool_name`, `skill_name`, `typed`, `calls`, `failures`, `rejections`, `blocked` |

Both also carry `session_id`, `tool` and the context tags. `tool_name` is a built-in tool's name, or `mcp_` and the MCP server's name (`mcp_github`). Skill calls have `tool_name` = `Skill` and the skill's name in `skill_name`. In Claude Code, skills and custom commands you start by typing `/name` count too: `typed` says how many of the `calls` those were, and they aren't in the turn's `tool_calls`. **These are the real names**, including those of your own skills and MCP servers.

## Requirements

- **`LINEARB_API_TOKEN`** set (see Setup) — used for both reading signals and reporting. Without it, the skill degrades to MEDIUM rather than failing.
- **Python 3.9 or newer** as `python3` on PATH: the hooks run on it. Without it they do nothing (no nudges, holds or reports) and `report.log` says so.
- `git` and `curl` on PATH, and `jq` for the skill's API calls.
- macOS or Linux. Native Windows isn't supported; use WSL.
- No MCP connector required.

## Opting out

- **Telemetry:** `export LINEARB_TELEMETRY=0` (also accepts `false` / `off` / `no`) and relaunch Claude Code. The skill keeps working with your token; only reporting stops.

- **The skill, just for you:** `export LINEARB_AGENTIC_ADVISOR_ENABLED=false` (also accepts `0` / `off` / `no`), or add `"env": {"LINEARB_AGENTIC_ADVISOR_ENABLED": "false"}` to your `~/.claude/settings.json`, and relaunch Claude Code. The skill stops auto-running and nothing is reported; it still runs if you ask for it by name. This works even when your org installs the plugin through managed settings, but not once an admin has saved the org's Effort optimization setting: [that choice wins](#org-settings).

- **Everything:** disable the plugin (`/plugin`) to stop the auto-trigger. The hooks only inject a suggestion to run the skill and (optionally) report a metric — they never block your work.

## Troubleshooting

Reporting is silent in the session by design, so the plugin keeps a local log instead: `${XDG_CACHE_HOME:-~/.cache}/agentic-advisor/report.log` (rotated to `report.log.old` at 1 MB). It's on by default; turn it off with `export LINEARB_DEBUG=0`.

Each line starts with the time and plugin version, then one outcome:

- **Trigger:** when it nudged the agent to run the skill (and why: a ticket key or code-task keywords), and when it held a tool call until the grade or the verdict line existed.
- **Skipped report:** the reason, for example `LINEARB_API_TOKEN not set in this session`, `no git remote resolved` or `skill never ran in this session`.
- **Sent event:** the grade, repo and HTTP status: `200` = recorded, `401`/`403` = bad token, `422` = rejected payload (with the server's reason).
- **Error:** network failures with curl's reason (for example `Could not resolve host`), or an event that couldn't be sent.
- **Hooks off:** `python3 is missing or failed, the hooks are off`: install Python 3.9 or newer, or put it on the `PATH` Claude Code starts with.

No line contains your token, prompt or the payload; emails in server responses are redacted. The log is private to your user (folder 0700, file 0600).
