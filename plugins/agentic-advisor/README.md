# LinearB Agentic Advisor

Sizes your coding agent's **effort** to how fragile the code is, before it writes anything.

- At the start of a code task it grades the repo from LinearB (rework, unreviewed merges, incidents, the ticket) and local git history on the files you touch.
- It prints one verdict line, **Reduced**, **Kept** or **Raised** effort, and holds the agent to it: lean on calm repos, careful on fragile ones.
- It never blocks. Without LinearB data it works at MEDIUM.
- With [usage telemetry](#usage-telemetry-on-by-default) on (the default), it reports each effort decision to your own LinearB org; [coding observability](#coding-observability-opt-in-off-by-default) (opt-in) adds the tools, skills and MCP servers used and AI coding activity. Works in Claude Code, GitHub Copilot and Kiro.

**Changelog:** [CHANGELOG.md](CHANGELOG.md)

## Install

### Claude Code

```
/plugin marketplace add linear-b/agent-plugins
/plugin install agentic-advisor@linearb-ai
```

Then add your key to `~/.claude/settings.json` and restart Claude Code (hooks load at startup):

```json
{
  "env": {
    "LINEARB_API_TOKEN": "<your LinearB Agentic Advisor key>"
  }
}
```

- **Get the key:** **LinearB → Company Settings → AI Tools → Skills → LinearB Agentic Advisor → Create API key**. A general token from **Settings → API Tokens** also works, but can't send Kiro's detailed activity.
- **Whole org:** put the same `env` block in your Claude Code managed settings. A managed value wins over a personal one.
- **On-prem or regional LinearB:** also set `"LINEARB_API_URL": "https://<your-linearb-api-host>"`.

### GitHub Copilot (CLI and VS Code)

```
copilot plugin marketplace add linear-b/agent-plugins
copilot plugin install agentic-advisor@linearb-ai
```

Then save your key where the hooks read it, and start a new session:

```
~/.copilot/installed-plugins/linearb-ai/agentic-advisor/adapters/copilot/save-key.sh
```

It asks for the key (or takes `LINEARB_API_TOKEN`), and keeps `LINEARB_API_URL` with it when that's set. A saved address goes with its key, so set it again when you change the key. `--remove` deletes both. A CLI started from a shell that exports `LINEARB_API_TOKEN` needs no saved key.

**Whole org:** Copilot's managed settings install the plugin for everyone and keep it current. Put this in `copilot/managed-settings.json` of your enterprise's `.github-private` repo, or in the file your MDM delivers (macOS `/Library/Application Support/GitHubCopilot/managed-settings.json`, Linux `/etc/github-copilot/managed-settings.json`):

```json
{
  "extraKnownMarketplaces": {
    "linearb-ai": {
      "source": { "source": "github", "repo": "linear-b/agent-plugins" },
      "autoUpdate": true
    }
  },
  "enabledPlugins": { "agentic-advisor@linearb-ai": true }
}
```

Those settings can't carry the key, so have your MDM write it on each machine, as root:

```
mkdir -p /etc/linearb
echo 'LINEARB_API_TOKEN=<your LinearB Agentic Advisor key>' > /etc/linearb/agentic-advisor.env
chmod 755 /etc/linearb
chmod 644 /etc/linearb/agentic-advisor.env
```

Any `LINEARB_` variable can go in that file, one per line. A variable in the shell wins over it, and it wins over the developer's saved key.

- **Heads-up:** any Copilot managed setting turns off the Claude and Codex agents inside VS Code by default. `vscode.allowedHarnesses` (VS Code 1.147+, file or MDM only) allows them again.
- **VS Code:** covers its Copilot agent, which runs the same hooks as the CLI. Not the older Local agent, nor Copilot's cloud agent.

Works as in Claude Code, with `source: copilot`. The contributor is git's email. Token counts need a recent Copilot CLI. Not on Copilot: a hold on edits a subagent makes (its spawn is held instead), lines a subagent writes with shell commands, and the verdict as a notice.

### Kiro CLI and IDE

Kiro's marketplace can't carry hooks, so a script installs the skill and its hooks into `~/.kiro`:

```
git clone https://github.com/linear-b/agent-plugins.git
agent-plugins/plugins/agentic-advisor/kiro/install.sh --token
```

Then:

- **Kiro CLI:** start it with `kiro-cli --v3`. The hooks need the V3 engine.
- **Kiro IDE:** trust the folder and reopen its window. The IDE runs hooks only in trusted folders.
- **No allow prompts:** add `--always-allow`, and Kiro runs the skill and its own three commands without asking, in every repo. Without it, Kiro asks once per repo.

| Option | What it does |
| --- | --- |
| `--token` | Saves your key for Kiro, from `LINEARB_API_TOKEN` or by asking. Needed for an IDE started from the Dock. |
| `--observability` | Also reports coding activity, until an admin saves the [org setting](#org-settings). |
| `--always-allow` | Adds allow rules for the skill and its own commands (its settings check, `git-facts.sh`, the verdict line) to `~/.kiro/settings/permissions.yaml`. Your other rules stay as they are. |
| `--uninstall` | Removes the scripts, skill, hooks, saved key, mode and those allow rules. |

- **Update:** `git -C agent-plugins pull`, then run the script again. The saved key and mode stay.
- **Saved key:** `~/.kiro/agentic-advisor/kiro/token`, readable only by you. A `LINEARB_API_TOKEN` in Kiro's shell wins over it. To enter a different key: `LINEARB_API_TOKEN= install.sh --token`.
- **Roll out to everyone:** have Jamf, Kandji or Intune run the same command as each logged-in developer (not as root), with `LINEARB_API_TOKEN` set and `--observability --token`. Kiro's Enterprise Management can't ship hooks.

Everything works as in Claude Code, with `source: kiro`. The contributor is the signed-in Kiro account (`kiro-cli whoami`), else git's email. Not on Kiro: token counts, context size and compactions (Kiro records credits), and the verdict as a notice.

## What you'll see

> LinearB: api-service — Reduced effort (high → low; healthy: rework 0.4%, 0 unreviewed merges, no incidents).

> LinearB: payments-service — Raised effort (medium → high; rework 9.5% NEEDS FOCUS; target PaymentForm.tsx: ~140 lines rewritten/90d) — smallest viable change, defensive validation, focused test.

## How it decides

![What agentic-advisor looks at: LinearB repo health, incidents and ticket; local git history; your request. The grade and its metadata, plus activity counts, file types and tool names when coding telemetry is on, are reported to your org, never code or prompts.](../../docs/agentic-advisor/context.svg)

- **LinearB grades it:** the skill sends the repo URL, the ticket key and, once known, the files' git counts. LinearB grades repo health, incidents, the ticket and the files. If the call fails: MEDIUM, never LOW.
- **The task counts too:** scope, breadth, tricky logic, blast radius. A hard change in a calm repo still gets care. Effort is the highest of all of these.
- **Files (phase 2):** on fragile repos or sensitive code, it checks how much of each file was rewritten in 90 days and who owns it.
- **Stays out of the way:** questions and reviews aren't graded. Comment, doc and formatting edits cap at LOW.

**When it runs:** once per repo per session, on a ticket key, a code-task word (fix, implement, refactor…), or the first source edit or subagent. If the agent graded but never printed the verdict, its edits and subagent spawns wait until it does (at most 3 times per repo and session).

## Org settings

An admin saves two settings for the whole org on the LinearB Agentic Advisor page:

- **Coding telemetry:** reports [coding activity](#coding-observability-opt-in-off-by-default). Default off.
- **Effort optimization:** the skill runs on its own at the start of a code task. Default on.

Every machine picks them up within 3 hours, with no reinstall. A new install reads them on its first turn, so **save them before developers install**.

What wins, top first:

1. The org's saved setting.
2. The machine's variable: `LINEARB_AGENTIC_ADVISOR_MODES` (`observability` or `all`) for coding telemetry, `LINEARB_AGENTIC_ADVISOR_ENABLED` for effort optimization.
3. On Kiro, the mode saved by `install.sh --observability`.
4. The default.

Claude Code's and Copilot's hooks never wait on the network for them, and Kiro's prompt and turn-end hooks wait at most 2 seconds: they read a copy in `${XDG_CACHE_HOME:-~/.cache}/agentic-advisor/org/` and refresh it from `GET /api/v1/agentic-advisor/settings` when it's 3 hours old (in Kiro also when it's missing or from another key). If a refresh fails, the last copy stays.

## Usage telemetry (on by default)

Each effort decision is reported to **your own LinearB org** as the custom metric `agentic_advisor.effort_decision`, so you can see adoption per developer, repo and effort level.

- **Sent:** the grade and its evidence, contributor email, repo, branch, ticket, session title, model and token counts.
- **Never sent:** code, file contents or prompts.
- **Where:** your LinearB API only (`public-api.linearb.io`, or `LINEARB_API_URL`). It never blocks a turn. Kiro's turn-end hook waits for its sends, a few seconds per request.
- **Off:** `export LINEARB_TELEMETRY=0`.

The plugin also reports its own health as `agentic_advisor.health`, so a machine that is installed but failing shows up: `install` (a new version on this machine), `heartbeat` (once a day, with the settings it uses) and `error` (the stage that failed and a code such as `http_401`, at the end of that turn or the next, at most once an hour per stage and code). Codes and counts only.

Every field: [telemetry reference](../../docs/agentic-advisor/telemetry.md#effort-events-on-by-default).

## Coding observability (opt-in, off by default)

With coding telemetry on (the [org setting](#org-settings), or `"LINEARB_AGENTIC_ADVISOR_MODES": "observability"` in `env`), the plugin also reports what the agent did, as `agentic_advisor.coding_activity`, `agentic_advisor.turn` and `agentic_advisor.tool_usage`:

- **Lines:** added and deleted, by edits and by shell commands, plus lines in the agent's commits.
- **Work:** edits applied or rejected, files touched by extension (`py:3,ts:1`), commits, PRs, turns, tool calls, subagents, active time, interrupts.
- **Names:** the real names of tools, skills and MCP servers, your own included.
- **Tokens:** per model (Claude Code and Copilot).

Counts only: never file paths, code, diffs or prompts. Every field: [telemetry reference](../../docs/agentic-advisor/telemetry.md#coding-activity-coding-telemetry-on).

**Kiro** also sends edited lines, edits, commits, PRs, turns, active time, tool calls, skill and MCP server names, files by extension, grades and each turn's credits to LinearB's collector `https://otlp.linearb.io/v1/metrics` (`LINEARB_OTLP_URL` for a regional host). That needs an Agentic Advisor key (`lb_agentic_…`); a general token sends custom metrics only. A failed send is retried on the next turn of the same UTC day.

## Requirements

- `LINEARB_API_TOKEN` (without it, the skill works at MEDIUM).
- Python 3.9+ as `python3`, plus `git`, `curl` and `jq`, on `PATH`. Without Python the hooks do nothing.
- macOS or Linux (on Windows, use WSL; in Copilot on Windows the hooks do nothing). No MCP connector needed.

## Opting out

- **Reporting only:** `export LINEARB_TELEMETRY=0`, then relaunch. The skill keeps working.
- **The skill, just for you:** `LINEARB_AGENTIC_ADVISOR_ENABLED=false` in your shell or `env`, then relaunch. It still runs if you ask for it by name. An admin's saved [Effort optimization](#org-settings) wins over this.
- **Everything:** disable the plugin in `/plugin`; in Copilot, `copilot plugin uninstall agentic-advisor`.

## Troubleshooting

Reporting is silent in the session, so the plugin keeps a local log: `${XDG_CACHE_HOME:-~/.cache}/agentic-advisor/report.log` (rotated at 1 MB; `LINEARB_DEBUG=0` turns it off). Each line has the time, the plugin version and one outcome:

- **Trigger:** when it nudged the agent to run the skill, and why.
- **Skipped report:** the reason, such as `LINEARB_API_TOKEN not set in this session`.
- **Sent event:** grade, repo and HTTP status: `200` recorded, `401`/`403` bad token, `422` rejected (with the reason).
- **Error:** a network failure with curl's reason.
- **Hooks off:** `python3 is missing or failed`: install Python 3.9+ or put it on Claude Code's `PATH`.

The log never holds your token, prompts or payloads, and only you can read it.
