## Signals on Kiro (read first)

On Kiro the plugin's prompt hook has already fetched this repo's LinearB signals and added them to your context, in a block that starts `LinearB signals (fetched by the plugin hook …)`: the repo and its id, the last 30 days' `commit.activity.rework.rate` (already a percentage) and `pr.merged.without.review.count`, the org's newest incidents (`ended_at: null` = still open), and the ticket named in the prompt or branch. Grade from those figures with the rules below, as if you had fetched them. Never call the LinearB API, and never read a token or a token file.

- **No block in your context** (a later prompt in the session): reuse this repo's verdict from earlier in the conversation or the 24h cache below; with neither, grade **MEDIUM** with the evidence `LinearB signals not provided`.
- **`unavailable: LINEARB_API_TOKEN not set`** → grade **MEDIUM** with that evidence, print the verdict, then tell the user in one sentence that LinearB signals stay off until they run the plugin's `kiro/install.sh --token`.
- **`unavailable: the token was refused`** → grade **MEDIUM (signals unavailable)** and tell the user to save a valid token with `kiro/install.sh --token`.
- **Any `unavailable` or `not found` line is missing data, not a calm repo:** never grade LOW from it.
- **Change-area (phase 2) on Kiro:** skip the grade endpoint call (it needs the token). Run `git-facts.sh` and grade the files from its counts with the reading rules, as on a failed call.
