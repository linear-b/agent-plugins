<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/banner-dark.svg">
    <img src="docs/banner-light.svg" alt="LinearB Agent Plugins: engineering context from LinearB, right inside your AI coding agent. Effort advice and AI usage for Claude Code, GitHub Copilot and Kiro" width="100%">
  </picture>
</p>

<p align="center">
  <a href="plugins/agentic-advisor"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Flinear-b%2Fagent-plugins%2Fmain%2Fplugins%2Fagentic-advisor%2F.claude-plugin%2Fplugin.json&query=%24.version&label=agentic-advisor&color=383F48" alt="agentic-advisor version"></a>
  <a href="https://docs.claude.com/en/docs/claude-code/plugins"><img src="https://img.shields.io/badge/Claude%20Code-plugin%20marketplace-D97757?logo=claude&logoColor=white" alt="Claude Code plugin marketplace"></a>
  <a href="https://github.com/linear-b/agent-plugins/actions/workflows/ci-workflow.yml"><img src="https://github.com/linear-b/agent-plugins/actions/workflows/ci-workflow.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/linear-b/agent-plugins" alt="License: Apache-2.0"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#privacy--telemetry">Privacy</a> ·
  <a href="plugins/agentic-advisor/CHANGELOG.md">Changelog</a> ·
  <a href="SECURITY.md">Security</a>
</p>

---

AI agents write code the same way whether the target is a calm, well-tested module or a file that's been rewritten five times this quarter. These plugins give the agent the context a senior engineer would have: how healthy the repo is, how fragile the files are, and how much care the change deserves.

They also show you how your team works with AI agents. With usage telemetry on (the default), each effort decision is reported to your own LinearB org; coding observability (opt-in) adds the tools, skills and MCP servers the agent used and how much code it wrote. Works in Claude Code, GitHub Copilot and Kiro.

## Plugins

| Plugin | What it does | Docs |
| --- | --- | --- |
| [**agentic-advisor**](plugins/agentic-advisor) | LinearB Agentic Advisor, for Claude Code, GitHub Copilot and Kiro. **Effort:** before writing code, grades how fragile the target is (LinearB rework, incidents and unreviewed merges, plus local git history on the files being touched) and holds the agent to a matching **LOW / MEDIUM / HIGH** effort level: lean on calm repos, defensive on fragile ones. **Usage:** with telemetry on (the default), reports each decision to your LinearB org; coding observability (opt-in) adds tools, skills, MCP servers and AI coding activity. | [README](plugins/agentic-advisor) |

## Quick start

**1. Add the marketplace and install** (in Claude Code):

```text
/plugin marketplace add linear-b/agent-plugins
/plugin install agentic-advisor@linearb-ai
```

**2. Create the key** (**LinearB → Company Settings → AI Tools → Skills → LinearB Agentic Advisor → Create API key**; it shows the key and the managed-settings JSON to copy) and add it to `~/.claude/settings.json` under `env`, so every Claude Code session gets it however you launch it:

```json
{
  "env": {
    "LINEARB_API_TOKEN": "<your LinearB Agentic Advisor key>"
  }
}
```

A general LinearB API token (**Settings → API Tokens**) also works, but only an Agentic Advisor key (`lb_agentic_…`) sends Kiro's detailed activity to LinearB's collector.

**3. Restart Claude Code.** Hooks and the skill read the environment at launch.

**Using GitHub Copilot?** Copilot CLI and VS Code install from the same marketplace: see [GitHub Copilot](plugins/agentic-advisor#github-copilot-cli-and-vs-code).

**Using Kiro?** Kiro CLI and the Kiro IDE install with a script instead: see [Kiro CLI and IDE](plugins/agentic-advisor#kiro-cli-and-ide).

<details>
<summary><strong>Prefer one terminal command?</strong></summary>

```sh
claude plugin marketplace add linear-b/agent-plugins && claude plugin install agentic-advisor@linearb-ai
```

Then run `/reload-plugins` in Claude Code, or restart it if you just added the token.
</details>

<details>
<summary><strong>Rolling out to your whole org?</strong></summary>

Admins can install and enable the plugin for every developer from **Claude.ai admin console → Claude Code → Managed settings**:

```json
{
  "env": {
    "LINEARB_API_TOKEN": "<your LinearB Agentic Advisor key>"
  },
  "extraKnownMarketplaces": {
    "linearb-ai": {
      "source": { "source": "github", "repo": "linear-b/agent-plugins" },
      "autoUpdate": true
    }
  },
  "enabledPlugins": {
    "agentic-advisor@linearb-ai": true
  }
}
```

The token in managed settings is pushed to every developer's machine. Use a token created for this purpose, so you can rotate it on its own.
</details>

**Stay up to date:** third-party marketplaces don't auto-update by default. Enable it in `/plugin` → Marketplaces → `linearb-ai` → Enable auto-update, or run `claude plugin update agentic-advisor@linearb-ai` and restart. See the [changelog](plugins/agentic-advisor/CHANGELOG.md) for what changed in each release.

## What you'll see

Start a code task (`fix the retry bug in billing/client.ts`) and the agent prints its verdict before it edits anything:

> LinearB: api-service — Reduced effort (high → low; healthy: rework 0.4%, 0 unreviewed merges, no incidents).

> LinearB: payments-service — Raised effort (medium → high; rework 9.5% NEEDS FOCUS; target PaymentForm.tsx: ~140 lines rewritten/90d) — smallest viable change, defensive validation, focused test.

## How it works

<p align="center">
  <img src="docs/agentic-advisor/context.svg" alt="What agentic-advisor looks at: LinearB repo health, incidents and ticket; local git history on the files you touch; and your request. Effort is the highest of the three. The grade and its metadata, plus activity counts, file types and tool names when coding telemetry is on, are reported to your own LinearB org, never code or prompts." width="100%">
</p>

- **Repo health** comes from LinearB's public API: rework rate (bands match LinearB's own benchmark), unreviewed merges and recent incidents.
- **Task complexity** is graded from the request itself, so a demanding change in a calm repo still gets real care.
- **Change area** runs when the repo already grades MEDIUM/HIGH or the change touches sensitive code (auth, payments, migrations, concurrency, public API, crypto). It looks at the exact files being touched, using local git history only: how much existing code was rewritten over 90 days, and who owns it.
- **It never blocks.** If LinearB is unreachable or no token is set, the grade falls back to MEDIUM and work continues.

See the [plugin README](plugins/agentic-advisor) for triggers, the full grading rules and configuration.

## Requirements

- [Claude Code](https://docs.claude.com/en/docs/claude-code) with plugin support, [GitHub Copilot](https://github.com/features/copilot) (CLI or VS Code), or [Kiro](https://kiro.dev) (CLI or IDE, V3 engine)
- A [LinearB](https://linearb.io) account and an API token (`LINEARB_API_TOKEN`): a LinearB Agentic Advisor key, created as in the [quick start](#quick-start), or a general org API token
- `git`, `curl`, `jq` and Python 3.9 or newer (`python3`) on your `PATH`, on macOS or Linux (on Windows, use WSL)

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `LINEARB_API_TOKEN` | *(none)* | LinearB org API token. Used to read health signals and to report usage. |
| `LINEARB_API_URL` | `https://public-api.linearb.io` | Point at a regional or on-prem LinearB API. |
| `LINEARB_TELEMETRY` | `1` | Set to `0` to turn off usage reporting. Not recommended: the plugin keeps working, but your usage won't show up in LinearB dashboards. |
| `LINEARB_DEBUG` | `1` | Local troubleshooting log at `${XDG_CACHE_HOME:-~/.cache}/agentic-advisor/report.log` (rotated at 1 MB): trigger nudges, each report's outcome (skip reason, HTTP status, or error with its reason). Set to `0` to turn it off. No line contains the token, prompt or payload. |

## Privacy & telemetry

The plugin reports each effort decision to **your own LinearB org**, the one your token belongs to, as the custom metric `agentic_advisor.effort_decision`. That lets you see adoption and grades per developer and repo inside LinearB. Nothing is sent anywhere but LinearB: your LinearB API, plus LinearB's collector (`otlp.linearb.io`) on Kiro with coding telemetry on.

- **What's sent:** the grade and its one-line evidence, repo, branch, session title, contributor email and token counts. The [full field list](docs/agentic-advisor/telemetry.md) is in the telemetry reference.
- **With [coding observability](plugins/agentic-advisor#coding-observability-opt-in-off-by-default) on (off by default):** also activity counts, files touched by extension, and the names of the tools, skills and MCP servers used, including your own.
- **What's never sent:** source code, file contents or the full text of your prompts.
- **Turn it off** with `export LINEARB_TELEMETRY=0`. We don't recommend it: your usage then won't appear in your LinearB dashboards.
- **Token handling:** the API token is passed to `curl` on stdin, never as a command-line argument, and is never printed or logged.

## Security

Please report vulnerabilities privately to **security@linearb.io**. Don't open a public issue. See [SECURITY.md](SECURITY.md).

## Support

Questions or problems? Open a [GitHub issue](https://github.com/linear-b/agent-plugins/issues) or email **support@linearb.io**.

## License

[Apache-2.0](LICENSE) © LinearB, Inc.
