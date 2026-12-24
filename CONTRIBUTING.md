# Contributing

## Where things are

```text
.claude-plugin/marketplace.json   the marketplace: lists the plugins
plugins/agentic-advisor/          what users install
  .claude-plugin/                 the plugin's manifest
  skills/                         the skill's instructions
  hooks/                          the engine every agent runs; hooks.json starts it in Claude Code
  adapters/<agent>/               runs the engine in another agent
  adapters/common/                what the adapters share
  kiro/install.sh                 the path in our setup instructions: keep it
tests/agentic-advisor/            not shipped; golden/ holds a recorded session per agent
```

## Adding an agent

1. Add `adapters/<agent>/`: a subclass of `Session` and `Adapter` (`adapters/common/adapter.py`), and a converter from the agent's session log to Claude Code's transcript. The engine in `hooks/` stays the same.
2. Add a subclass of `Agent` to `tests/agentic-advisor/e2e_cases.py` that installs the plugin as a user of that agent does, then record its session with `UPDATE_GOLDEN=1 tests/agentic-advisor/e2e_test.sh`. Read the new `golden/<agent>.json`; the other agents' files must not change.
3. Add `tests/agentic-advisor/<agent>_test.sh` for what only that agent does.

## Releasing a plugin change

Claude Code only delivers an update when a plugin's `version` changes, so any PR that changes what a plugin runs (hooks, skills, manifest) must:

1. Bump `version` in `plugins/<plugin>/.claude-plugin/plugin.json`, and the same one in `.plugin/plugin.json` (Copilot's copy) when the plugin has it (SemVer: fix = patch, new behavior = minor, breaking = major).
2. Add a `## [x.y.z] - YYYY-MM-DD` section to `plugins/<plugin>/CHANGELOG.md`.

README-only and CHANGELOG-only edits don't need a bump. CI enforces this (`scripts/version-guard.sh`). After merge, the "Create Tag on Merge and Release" workflow tags `<plugin>--vX.Y.Z` and publishes a GitHub Release with that changelog section.

## Checks to run locally

```bash
claude plugin validate --strict .
for dir in plugins/*/; do claude plugin validate --strict "$dir"; done
shellcheck plugins/*/{hooks,kiro}/*.sh plugins/*/adapters/*/*.sh scripts/*.sh tests/*/*.sh
for t in tests/*/*_test.sh; do "$t"; done
scripts/version-guard.sh origin/main
```
