## Signals on Kiro (read first)

On Kiro the plugin's prompt hook has already asked LinearB to grade this repo and added the answer to your context, in a block that starts `LinearB signals (fetched by the plugin hook …)`: `{repo, grade, evidence, decision_id}`. `grade` (LOW/MEDIUM/HIGH) is the repo-health axis — the repo's health, the org's incidents and the ticket named in the prompt or branch, graded by LinearB — and `evidence` names what drove it, with the real figures. Use `repo` as the repo name in the verdict. Never call the LinearB API, and never read a token or a token file.

- **No block in your context** (a later prompt in the session): reuse this repo's verdict from earlier in the conversation; without one, grade **MEDIUM** with the evidence `LinearB signals not provided`.
- **`unavailable: LINEARB_API_TOKEN not set`** → grade **MEDIUM** with that evidence, print the verdict, then tell the user in one sentence that LinearB signals stay off until they run the plugin's `kiro/install.sh --token`.
- **`unavailable: the token was refused`** → grade **MEDIUM (signals unavailable)** and tell the user to save a valid token with `kiro/install.sh --token`.
- **Any other `unavailable` line is missing data, not a calm repo:** grade **MEDIUM**, never LOW.
- **Change-area (phase 2) on Kiro:** when an edit of yours is held for the grade, the hook sends that file's local git counts in its call, so the block it adds then grades the file too (`evidence` names it): use that grade. For the other files you'll touch, run `git-facts.sh` and grade them from its counts with the rules for a failed call; never send them yourself (that call needs the token).
- **Run this skill's commands exactly as written**, script paths unquoted and without saving output to a variable: Kiro's allow rules only match that form, so anything else makes the developer approve it again.
