# Changelog

## [1.18.0] - 2026-12-23

### Added

- GitHub Copilot: the plugin works in Copilot CLI and in VS Code's Copilot agent, from the same marketplace, with `source: copilot`. The grade is in the context at the first prompt, edits and subagent spawns wait for the verdict, and effort decisions, coding activity, turns, tools, tokens and health are reported. The hook asks LinearB for the grade, so the model never needs the key.
- `adapters/copilot/save-key.sh` saves the key for Copilot, whose settings can't carry it. A company can write it to `/etc/linearb/agentic-advisor.env` instead.

### Fixed

- A verdict printed after a typed `/agentic-advisor` counts, in every agent. The agent's edits were still held, up to 3 times, unless it ran the skill again itself.

## [1.17.3] - 2026-12-23

### Changed

- Kiro's code moved to `adapters/kiro/`, and what another agent's adapter can use too to `adapters/common/`. Nothing changes for users: `kiro/install.sh` and `~/.kiro/agentic-advisor/kiro/` still work.

## [1.17.2] - 2026-12-23

### Fixed

- Claude Code cloud sessions report the signed-in person instead of `noreply@anthropic.com`, git's email in every cloud session, and file ownership is judged for that person too.
- A session that starts outside a repo and then works in one reports the branch it worked on. It was sent without one.

## [1.17.1] - 2026-12-22

### Fixed

- Health: when its state can't be saved (a full disk, a permissions error), nothing is sent and the queued failures are kept, instead of an `install` and a `heartbeat` at every turn. A failed save no longer leaves a temp file behind, and a health event that can't be queued again for its retry is now logged.

## [1.17.0] - 2026-12-22

### Added

- Kiro: `install.sh --always-allow` adds allow rules for the skill and its own commands to `~/.kiro/settings/permissions.yaml`, so Kiro stops asking in every repo; `--uninstall` removes them and leaves the developer's other rules as they were.

### Changed

- Kiro's copy of the skill runs its scripts by absolute path, unquoted, and without saving their output to a variable, the only form a Kiro allow rule matches. Its first call is now `skill-state.sh`.

## [1.16.0] - 2026-12-22

### Added

- Health reporting, in Claude Code and Kiro: the custom metric `agentic_advisor.health` tells LinearB when a machine installs a new version, that it's alive (once a day, with the settings it uses), and which stage failed and why (settings fetch, grade, sends, OTLP, a hook crash), at the end of the turn it failed in (on Claude Code a failed send at the next report). The same failure is sent at most once an hour, with a count; a health event that got no answer or a 5xx is sent again at the next report.

## [1.15.2] - 2026-12-21

### Fixed

- Kiro: the prompt hook fetches the org's settings when the saved copy is missing, stale or from another key, so the first turn after an install or a key change counts shell-made lines. A key change no longer waits 15 minutes for the new org's settings.
- Kiro: the LinearB figures call at the prompt is capped at 6 seconds (was 8), so it and the settings fetch stay inside Kiro's 10-second hook limit.

## [1.15.1] - 2026-12-20

### Changed

- The plugin, the skill and the Kiro installer show the name "LinearB Agentic Advisor". Identifiers (`agentic-advisor`, `agentic_advisor`) are unchanged.

## [1.15.0] - 2026-12-20

### Added

- [Org settings](README.md#org-settings): Claude Code and Kiro follow the org's **Coding telemetry** and **Effort optimization** settings, saved by an admin in LinearB, within about 3 hours and with no reinstall. The hooks read a saved copy, refreshed every 3 hours, and never wait on the network; a failed refresh keeps the last copy. Kiro: run `kiro/install.sh` again.

### Changed

- **An admin's saved choice beats your personal `LINEARB_AGENTIC_ADVISOR_ENABLED` switch** and `LINEARB_AGENTIC_ADVISOR_MODES`. Until an admin saves a choice, both work as before. With Effort optimization off, the skill stops running on its own and its reports stop, as `LINEARB_AGENTIC_ADVISOR_ENABLED=false` does; coding telemetry follows its own setting.

## [1.14.0] - 2026-12-20

### Added

- Kiro, observability mode only: with an Agentic Advisor key (`lb_agentic_…`), each report also goes to LinearB's OpenTelemetry collector (`https://otlp.linearb.io`, or `LINEARB_OTLP_URL`) as `linearb_agentic_advisor.*` metrics: edited lines, edits, commits, PRs, turns, tool calls, skills and MCP servers by name, grades, and Kiro's credits. Custom metrics are still sent as before; a general LinearB API token sends custom metrics only. A request that fails is saved without the key and sent again on the next turn of the same UTC day. Run `kiro/install.sh` again to update.

### Fixed

- Kiro: a resumed session (`kiro-cli chat --resume`) counts its next prompt as a new turn. Its time and tool calls no longer go to the turn before.

## [1.13.0] - 2026-12-17

### Changed

- Observability mode only: `agentic_advisor.tool_usage` carries the real names of MCP servers and skills, including your own. `tool_name` is `mcp_<server>`, where it was a well-known product or `mcp_other`. Each skill has its own event, with its name in the new `skill_name` tag. In Claude Code, skills you start by typing `/name` count too; the new `typed` tag says how many.

### Fixed

- Kiro: MCP calls are counted by server; they were all `other`. Loading an MCP tool no longer counts as a skill use.

## [1.12.1] - 2026-12-16

### Fixed

- Kiro: PRs the agent opens with the GitHub CLI are now counted (`prs` was always 0).
- Kiro IDE, Supervised mode: edits you reject in the review count as rejected, and edits you change while reviewing count as changed by you (both were always 0).
- Kiro IDE: a file the agent creates and then appends to in one go counts its lines once.
- Kiro IDE: an edit the advisor held back no longer counts as a proposed edit. Run `kiro/install.sh` again to update.

## [1.12.0] - 2026-12-15

### Added

- Kiro IDE: edited lines are now counted (they were reported as 0), and the hold before the first edit runs there. Run `kiro/install.sh` again, trust the folder and reopen its window.

### Fixed

- Kiro: edits made at the same time to one file, or while a shell command runs, count their lines once.

## [1.11.0] - 2026-12-15

### Changed

- The hooks are now written in Python and need **Python 3.9 or newer** as `python3`. Without it they do nothing and `report.log` says so; native Windows isn't supported. What you see is the same: the nudges, holds, verdict notices and settings didn't change, and events sent before the upgrade aren't sent again. `jq` is now needed only by the skill and the Kiro installer.
- A decision's time is when its verdict was printed, and a coding activity event's time is when the work happened, not when the report ran.
- Kiro: run `kiro/install.sh` again to update. The hook commands and the `git-facts.sh` command you already approved stay the same.

### Added

- Decision events carry `session_id`, `turn`, `decision_id` (the grade call behind the verdict) and `event_uuid`, so they can be joined with the other events.
- `agentic_advisor.skill_usage`: one event per run of the skill, also when it ends without a grade. An ungraded run is sent after the next prompt or at the session's end, as it may still be graded. A slash command ends the previous run.
- `agentic_advisor.advisor_context`: what LinearB answered to each grade call, or why there was no answer. An answer that arrives after a report goes out with the next one. On Kiro it's sent even when the skill never runs.
- Observability mode only: `agentic_advisor.turn`, one event per prompt with its active time, tokens and tool outcomes, and `agentic_advisor.tool_usage`, one per tool per turn. A turn's time doesn't depend on when the report runs.
- `report.log` says when an event couldn't be sent.

### Fixed

- Coding activity: a commit goes to the right repo in more commands: with an apostrophe in a shell comment, `git --git-dir`/`--work-tree`, an escaped path after `git -C`, a `cd` after `popd`, nested subshells, or a commit folder that is deleted later.
- Coding activity: a call that a hook, a permission rule or the user stopped claims no commit made meanwhile, and a failed commit in a command that also pushed isn't counted.
- Two repos graded at the same moment are both recorded: their events get distinct times.
- Coding activity: active time is right after a conversation is compacted.
- The token is masked if a server's error response repeats it, so it can't reach `report.log`.

## [1.10.0] - 2026-12-15

### Added

- Coding activity: `committed_lines_added` and `committed_lines_deleted`, the lines in the commits the agent made, read from local `git`. They cover files a script wrote outside the session's repo, such as another worktree, which were reported as 0 lines. Each commit counts once, an amend only for what it changed, and a merge as 0. `value` and the other line counts are unchanged.

### Fixed

- Coding activity: a commit is credited to the repo that got it. Git's own log decides among the folders the command names with `cd`, `pushd` or `git -C`, so commits after `set -e`, in two repos in one command, or after a `cd` in a subshell go to the right repo. A commit also counts when a later step of its command fails. When git shows no commit, the command's text decides, and a folder that depends on an unknown variable credits no repo instead of the session's. Pull requests follow the command's text.
- Coding activity: a report that covers several repos keeps all of them. Their events had the same time, so only one was kept.
- Kiro: a commit made with the shell tool's own folder argument is credited to that folder's repo.

## [1.9.1] - 2026-12-14

### Fixed

- Kiro: the installed skill no longer tells the model to call the grade endpoint itself in phase 2; it grades the files from `git-facts.sh` counts as the Kiro signals section says.
- Kiro: when a held edit's file history can't be read, the hook reports the signals as unavailable (MEDIUM) instead of sending a repo-only call whose grade looked like the file's.
- Kiro: a held edit's grade call keeps the task's ticket and `decision_id` from the prompt, in any repo, and an edit held after a new prompt is graded again instead of reusing the previous task's file grade.
- Kiro: coding activity counts lines changed by shell commands (`sed`, `perl`, heredocs), by comparing the repo's files right before and after each command. They were reported as 0. A moved file counts only the lines edited in it; Git LFS files aren't counted.
- Coding activity: a window with no turn, tool call, edit or token use (often at `SessionEnd`) no longer sends an all-zero event.
- Coding activity: files rewritten by `git --no-pager stash pop` and other git commands with leading options or env vars aren't counted as written lines.

## [1.9.0] - 2026-12-14

### Changed

- Every LinearB signal now comes from one endpoint, LinearB's grade endpoint: it grades the repo's health, the org's incidents and the ticket (and the files, once they're known), and returns the grade with its evidence. The skill no longer calls the repositories, measurements, incidents and issues endpoints, and no longer carries the grading thresholds or the 24-hour verdict cache. If the call fails, the grade is MEDIUM, never LOW. On Kiro the prompt hook makes that one call, and when an edit is held for the grade, the hook also sends the edited file's local git counts, so Kiro gets the file graded by LinearB too.

### Added

- Change-area grading (phase 2) reads local git through the new `git-facts.sh`: lines removed and fix-worded commits in 90 days, commits in a year, and blame shares. It follows renames and applies `.mailmap`. Only counts and shares are sent, never names, emails or file contents. When the files are named in the prompt, they go in the same single grade call. A shallow clone is marked incomplete, so its counts never show a file as calm. When the endpoint isn't available (and always on Kiro), the skill grades the same counts itself with a short list of rules: not your file raises one level, heavy rework is HIGH, a shallow clone is never below MEDIUM, and nothing is LOW because the call failed.

## [1.8.1] - 2026-12-08

### Fixed

- Kiro: reports are sent before the hook returns. Kiro kills what a hook leaves running when it exits, so a report sent in the background could be lost when a session ended right after the last turn, and the end-of-session hook's reports almost always were.

## [1.8.0] - 2026-12-07

### Added

- Kiro: `install.sh --token` saves the LinearB API token for Kiro, taken from `LINEARB_API_TOKEN` or typed at a hidden prompt, never from the command line. The hooks read it when the shell has no `LINEARB_API_TOKEN`, and on Kiro the prompt hook fetches the skill's LinearB signals itself and adds them to the context, so the model never handles the token (Kiro's approve-for-me check refuses a skill that calls an API with one), so a device-management tool can install it for every developer with one command. Flags now combine (`--observability --token`), and an update keeps the saved token.
- Kiro: reports carry the signed-in Kiro account's email (IAM Identity Center or Builder ID, from `kiro-cli whoami`) as the contributor, ahead of git's `user.email`, with `identity_source: kiro_account`.

## [1.7.0] - 2026-12-07

### Added

- Kiro CLI support (V3 engine): `kiro/install.sh` installs the skill and global Kiro hooks that run the same scripts through an adapter. The adapter rebuilds what the scripts read from the Kiro session file, so the grade-before-edit hold and the effort report work as in Claude Code, reported with `source: kiro`. `install.sh --observability` turns on coding activity for Kiro, with each edit's line counts taken from Kiro's file snapshots.

## [1.6.0] - 2026-12-07

### Added

- Coding observability, opt-in and off by default: set `LINEARB_AGENTIC_ADVISOR_MODES=observability` (or `all`) and, at every Stop and at SessionEnd, the plugin reports what the agent did since the last report as `agentic_advisor.coding_activity`, one event per repo: lines added and removed by edits and by shell commands, edits proposed, applied, rejected and changed by you, files and file types, commits and pull requests, turns, steered turns, interrupts, rejected tool calls, tool calls, subagents, active time and tokens per model, with the session id. Counts only, read from the session transcript; no paths, code or prompts are sent. Needs `python3`.

## [1.5.3] - 2026-11-24

### Fixed

- With Claude Code's sandbox on, the 24-hour repo-health cache couldn't be written to `~/.cache` ("operation not permitted"), so every task re-ran the LinearB calls. The skill now falls back to `$TMPDIR`, which the sandbox allows (or a per-user folder under `/tmp` when `$TMPDIR` is unset).
- A verdict now holds or releases edits only in the repo it names, so grading one repo no longer blocks or unblocks edits in another in the same session. A "skipped (not a code task)" line releases edits in its own repo only.
- On a medium or higher grade with no target file named, edits wait for the file-level (phase 2) line, held at most twice per repo and session.
- A verdict containing an apostrophe is shown in full: the hook reads the printed line, not the shell source.

## [1.5.2] - 2026-11-10

### Fixed

- The verdict now shows up at every effort level. The skill records it with one `printf` call, and a new PostToolUse hook shows that line to the user. At low effort the model used to keep the verdict in its thinking, so nothing was shown or reported until the hold blocked an edit.

## [1.5.1] - 2026-11-09

### Fixed

- Repo health is fetched with one measurements call per repo. A task spanning two repos had batched both ids into one call, which the API token refuses with a 403, and that 403 is no longer read as an expired token.

## [1.5.0] - 2026-11-04

### Changed

- The verdict now compares the grade with the model's current effort (`/effort`): `Raised effort (medium → high; …)`, `Kept effort (high; …)` or `Reduced effort (max → medium; …)`. It never raises past high, and a HIGH grade on xhigh or max is Kept.
- The decision event adds `effort_change` and `target_effort`; `effort_level` stays LOW/MEDIUM/HIGH, and the older `MEDIUM effort` lines are still reported.

## [1.4.7] - 2026-10-26

### Fixed

- The grade-before-edit hold now repeats until the verdict line is printed (at most 3 holds per repo and session, so it never walls). A prose summary of the grade, or switching to another file, no longer gets past it.
- Edits and subagent spawns go to that hold instead of a one-time reminder that let the edit through.
- The hook messages name the skill's SKILL.md file (only when it exists), so the agent can still grade when the skill is missing from its skill list. Reading that file counts as running the skill for the hold and the report.

## [1.4.6] - 2026-10-21

### Added

- A plugin icon (the LinearB mark) for the plugin directory.

### Changed

- A task that changes no code (reading, answering a question, reviewing a doc or screenshot, writing a comment) is no longer graded LOW: the skill prints `> LinearB: <repo> — skipped (not a code task)`, makes no calls, reports nothing, and the agent works with its normal care. LOW stays for trivial code edits (comments, formatting, renames).
- The skill states that the effort level governs code changes only and never lowers the care of reading, analysis or writing.
- "Skipped" means the task modifies no file; any file edit with no behavior change (code comments, doc files, formatting) is still LOW. The edit hold now waits for a real grade, so code work that follows a skipped run is graded first.

## [1.4.5] - 2026-10-18

### Changed

- The skill looks the repository up by its exact git remote URL (`/api/v1/repositories?http_url=`) instead of downloading the org's whole repository list, so it works with a limited Agentic Advisor API key.
- An SSH remote with a port (`ssh://git@host:2222/…`) now maps to the right HTTPS URL for that lookup.

## [1.4.4] - 2026-10-15

### Changed

- Setup now puts `LINEARB_API_TOKEN` in `~/.claude/settings.json` under `env` instead of a shell `export`, so every Claude Code session gets it however it is launched (the docs and the skill's missing-token hint both say so).

## [1.4.3] - 2026-10-15

### Fixed

- No more false prompt nudges: "auto-fix" / "auto fix" / "autofix" no longer counts as a code task, and a repo that was already graded and worked on isn't nudged again (another repo in the same session still is).

## [1.4.2] - 2026-10-15

### Fixed

- The 24-hour repo-health cache is now kept per LinearB environment: with `LINEARB_API_URL` pointing somewhere other than the default, a repo graded against one environment is no longer reused for another. Default (production) cache entries stay valid.

## [1.4.0] - 2026-10-13

### Added

- Per-user off switch: `LINEARB_AGENTIC_ADVISOR_ENABLED=false` (or `0` / `off` / `no`) stops the skill from auto-running, so there's no nudge, no hold and nothing reported. Set it in your shell or in `~/.claude/settings.json` under `env`; it works even when the plugin is installed through managed settings. The skill also checks it first, so Claude picking it on its own stops right away. The skill still runs when asked for by name.

### Changed

- When the skill graded but didn't print its verdict line, the next file read or edit now gets a one-time reminder instead of being blocked, so there's no red hook error and the call runs on the first try. The first-edit hold (grade before writing code) is unchanged.
- The "no readable transcript" log line now names the hook event and says whether the path was missing or the file wasn't found.

## [1.3.1] - 2026-10-13

### Fixed

- The grade now happens before work is handed to a subagent. The first subagent spawn in a repo is held once until the skill runs, like the first edit, and the agent is asked to pass the effort level on in the subagent's prompt. Before, a task that delegated its edits (common in scheduled tasks) was only graded at the main agent's first own edit, after the work was done. Read-only agents (Explore, Plan) are never held.
- Troubleshooting-log fixes from the 1.3.0 review that missed the release: curl's response and error files are now private (0600), emails are redacted before a server response is cut to length, the log no longer records the ticket key from the prompt, and the version prefix no longer needs jq.

## [1.3.0] - 2026-10-12

### Changed

- The troubleshooting log is now on by default, so a missing event can be diagnosed without asking the user to re-run anything. Turn it off with `LINEARB_DEBUG=0`. It stays local and private (0600), rotates at 1 MB, and never contains the token, prompt or payload.
- The log now covers the trigger hook too: when it nudged the agent to run the skill, and when it held a tool call for the grade or the verdict line.
- Every line starts with the plugin version.

### Added

- Errors are logged with their reason: network failures with curl's exit code and message, and rejected events (4xx/5xx) with the server's response, emails redacted.

## [1.2.0] - 2026-10-11

### Added

- Ticket context: when the prompt or branch names a ticket (e.g. `ABC-123`), the skill fetches its type, priority, estimate and labels from LinearB (one call, same token) and uses them to raise the task-complexity grade, e.g. a Highest-priority bug. Skipped silently when there's no key or no PM integration. ([#10](https://github.com/linear-b/agent-plugins/pull/10))

## [1.1.2] - 2026-10-11

### Added

- Opt-in troubleshooting log: `LINEARB_DEBUG=1` writes each report's outcome (skip reason or HTTP status) to `${XDG_CACHE_HOME:-~/.cache}/agentic-advisor/report.log`, rotated at 1 MB. Lines for sent events include the grade and repo name; no line contains the token, email, prompt or payload. The log stays private (folder 0700, file 0600, symlinked logs and rotation targets refused). ([#9](https://github.com/linear-b/agent-plugins/pull/9))

### Changed

- With no `LINEARB_API_TOKEN`, the verdict now says `LINEARB_API_TOKEN not set` and tells the user how to set it, instead of a generic "signals unavailable" that looked like a working setup. ([#9](https://github.com/linear-b/agent-plugins/pull/9))
- Hooks no longer fail under `set -u` when `HOME` and `XDG_CACHE_HOME` are both unset. ([#9](https://github.com/linear-b/agent-plugins/pull/9))

## [1.1.1] - 2026-10-08

### Fixed

- Send effort grades from interrupted turns at `SessionEnd` (tagged `backfill: session_end`). ([#4](https://github.com/linear-b/agent-plugins/pull/4))
- Retry a grade whose `Stop` fired before the repo was resolved. ([#4](https://github.com/linear-b/agent-plugins/pull/4))

## [1.1.0] - 2026-10-07

### Added

- Hold the next tool call once until the verdict line is printed, so grades kept in thinking are still recorded. ([#3](https://github.com/linear-b/agent-plugins/pull/3))
- Verdict line format documented in `SKILL.md`, with a `printf` fallback. ([#3](https://github.com/linear-b/agent-plugins/pull/3))

### Fixed

- Reporter reads the verdict from the `printf` call, not only from text. ([#3](https://github.com/linear-b/agent-plugins/pull/3))

## [1.0.0] - 2026-10-06

### Added

- `agentic-advisor` skill: grades LOW / MEDIUM / HIGH effort from LinearB signals and local git history. ([#1](https://github.com/linear-b/agent-plugins/pull/1))
- Trigger hook that runs the skill before the first code change in a repo. ([#1](https://github.com/linear-b/agent-plugins/pull/1))
- Opt-out usage telemetry to your own LinearB org (`LINEARB_TELEMETRY=0`). ([#1](https://github.com/linear-b/agent-plugins/pull/1))
