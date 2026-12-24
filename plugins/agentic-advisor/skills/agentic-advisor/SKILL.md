---
name: agentic-advisor
description: LinearB Agentic Advisor. Pulls LinearB health signals for a repository before and during code generation so the agent sizes its effort to the repo's current health — staying lean and token-efficient on healthy repos, getting more careful and defensive on fragile ones. Use automatically at the start of repo-scoped code-writing tasks such as adding a feature, fixing a bug, refactoring, implementing behavior, modifying files, writing functions, adding endpoints/components, reviewing a diff, or otherwise preparing code changes. This is writing-phase guidance, not a merge or deploy gate. Reads LinearB's public API directly via curl with a LINEARB_API_TOKEN (no MCP connector needed); degrades to MEDIUM effort when the token is missing or the API is unavailable.
---

# LinearB Agentic Advisor

> Before writing code, it grades how fragile the target is — from LinearB health signals and local git history — and holds the agent to a matching effort level (LOW/MEDIUM/HIGH): lean when the repo and files are calm, rigorous when the evidence says they're not.

Run this at the start of a code task to load the repo's current health signals, then let them set how much effort to spend writing the code. This is writing-phase guidance only — it does not gate merges, pushes, PRs, or deploys.

## Off switch (check first)

Your first Bash call starts with `printf 'enabled=%s org=%s effort=%s\n' "${LINEARB_AGENTIC_ADVISOR_ENABLED:-}" "$(cat "${XDG_CACHE_HOME:-$HOME/.cache}/agentic-advisor/org/effort-optimization" 2>/dev/null)" "${CLAUDE_EFFORT:-}"`. `effort` is the model's current effort level, used by the verdict (see Effort Change). `org` is the org's Effort optimization setting, saved by an admin in LinearB, and it wins: `off` means the skill is off, `on` means it's on whatever `enabled` says. When `org` is empty, the org hasn't chosen, and `enabled` printing `0`, `false`, `off` or `no` (any case) means the user turned it off. Unless the user asked for this skill by name, when it's off: stop here, print no verdict, and carry on with the task normally.

## Output contract (read this first)

Right after the repo sweep, your next step **must be one Bash call that prints this verdict line, verbatim in shape**:

```bash
printf '%s\n' '> LinearB: <repo> — <Raised|Reduced> effort (<current> → <new level>; <evidence>) — <plan>'
```

The two shapes:

> LinearB: <repo> — <Raised|Reduced> effort (<current> → <new level>; <evidence>) — <what you will do differently>
> LinearB: <repo> — Kept effort (<current>; <evidence>) — <what you will do differently>

- **A hook parses this exact line** to record the decision. Prose such as "repo health looks solid… I'll work harder" is not recognized: the decision is lost and nothing is reported.
- `Raised effort` or `Reduced effort`, then in the parentheses the model's current level, `→`, and the level to work at; `Kept effort` shows only the current level. Levels are lowercase (`low`, `medium`, `high`, `xhigh`, `max`); see Effort Change.
- Always use the `printf` Bash call, at every effort level: a hook records it and shows it to the user. Text alone can end up only in thinking, where nothing sees it.
- Explanation may follow, but the verdict comes first and is never reworded.
- **No code will change?** Print `> LinearB: <repo> — skipped (not a code task)` instead of a grade and stop (see the cheap exits). Nothing is reported.
- If it's missing, a hook blocks your first edit until the `printf` call runs.

Example: `> LinearB: api-service — Raised effort (medium → high; rework 3.4%, calm repo — but auth refactor with wide blast radius) — small behavior-preserving steps, tests green, confirm scope first.`

## Access (read first)

**If your context has a block that starts `LinearB signals (fetched by the plugin hook …)`, the hook already made this call** (as on GitHub Copilot). It has `{repo, grade, evidence, decision_id}` and `current_effort`. Use it: never call the API or read a token, and skip Repo Resolution and Signal Gathering.

- `current_effort` is the model's effort level, in place of `effort=` from your first Bash call.
- `unavailable: …` is missing data, not a calm repo: grade **MEDIUM**. When it says `LINEARB_API_TOKEN not set` or the token was refused, also tell the user in one sentence to run the plugin's `adapters/copilot/save-key.sh`, or to ask their admin when `/etc/linearb/agentic-advisor.env` exists (it wins over a saved key).
- Phase 2: the block of a held edit already grades that file. Grade your other files from the `git_facts.py` counts with the rules for a failed call; don't send them.

Without that block, make the call yourself:

Every signal comes from **one LinearB endpoint**, `POST /api/v1/agentic-advisor/grade`, over `curl` — no MCP connector needed. LinearB grades the repo's health, the org's incidents, the ticket and the files' git counts on its side and returns the grade with its evidence; the thresholds live there, not in this skill. The base URL defaults to `https://public-api.linearb.io`; on-prem or regional deployments override it with `LINEARB_API_URL`. Authentication is a single org-scoped token in the `LINEARB_API_TOKEN` environment variable (created in the LinearB UI: **Settings → API Tokens → Create API Token**). The token is fed to `curl` on stdin (`-H @-` plus `<<<"x-api-key: …"`), never as an argument, so it can't show up in process listings:

```bash
LB="${LINEARB_API_URL:-https://public-api.linearb.io}"; LB="${LB%/}"
AUTH=(-H @- -H "Content-Type: application/json")
set -o pipefail   # with curl -f, a failed request fails the whole pipeline instead of looking like an answer
```

**A failed call is not a calm repo.** With `-f`, any HTTP 4xx/5xx or timeout makes `curl` exit non-zero. Then grade **MEDIUM (LinearB signals unavailable)** — **never LOW from missing data** — and continue. **HTTP 401/403 means the token is invalid or expired:** stop calling, grade MEDIUM, and tell the user to refresh `LINEARB_API_TOKEN`.

**Token gate:** if `LINEARB_API_TOKEN` is empty, do **not** call — grade **MEDIUM** with the evidence `LINEARB_API_TOKEN not set`, print the verdict, then tell the user in one plain sentence that LinearB signals and usage reporting stay off until they add `LINEARB_API_TOKEN` to `~/.claude/settings.json` under `env` and restart Claude Code (see the plugin README). Then continue. Never block the task. The same token authenticates the grade call and the optional reporter hook.

## Before Gathering Signals (cheap exits)

Two checks that prevent wasted work — do them before any LinearB call:

- **Not a code task → no grade at all.** If the task will not modify any file (reading or explaining code, answering a question, reviewing a doc, ticket or screenshot, drafting a reply or message in chat), don't grade it: print `> LinearB: <repo> — skipped (not a code task)`, call nothing, and work with your normal care. A grade measures the risk of a code change; a LOW here would wrongly tell you to go light on accuracy. If the task later turns into a file edit, run the sweep then, before the first edit.
- **Trivial code edit → LOW, skip everything.** If the task edits any file but changes **no code behavior** (code comments, doc files, formatting/whitespace, a pure rename), skip signal gathering entirely: effort is **LOW**, add no defensive guards (there's no logic to protect), and don't call LinearB at all — this holds **even on a fragile repo**. Anything that changes behavior is **not** trivial and warrants the sweep below — note that a **constant-value change counts as behavioral** (e.g. a timeout, retry count, or feature-flag default), as does any conditional or logic edit.

## Repo Resolution

Infer the repo URL from the current working directory's git remote (LinearB matches it exactly), and the ticket key from the prompt or the branch:

```bash
raw="$(git -C "<cwd>" config --get remote.origin.url 2>/dev/null)"
case "$raw" in
  git@*:*)     url="https://$(printf '%s' "${raw#git@}" | sed 's#:#/#')" ;;
  ssh://git@*) rest="${raw#ssh://git@}"; host="${rest%%/*}"
               case "$host" in \[*) host="${host%%]*}]" ;; *) host="${host%%:*}" ;; esac   # drop an SSH port, keep an [IPv6] host
               url="https://$host/${rest#*/}" ;;
  *)           url="$raw" ;;
esac
case "$url" in *.git) : ;; *) url="${url%/}.git" ;; esac
rest="${url#*://}"; host="${rest%%/*}"   # drop user:token@ so a credential is never sent
case "$host" in *@*) url="${url%%://*}://${host##*@}${rest#"$host"}" ;; esac
key='<ABC-123>'   # single quotes: a pasted key never expands. From the prompt, else: git -C "<cwd>" branch --show-current | grep -oE '[A-Za-z][A-Za-z0-9]+-[0-9]+' | head -1
key="$(printf '%s' "$key" | tr '[:lower:]' '[:upper:]')"
[[ "$key" =~ ^[A-Z][A-Z0-9]+-[0-9]+$ ]] || key=""   # only a strict ticket key is sent
```

## Signal Gathering (the grade call)

One call grades the repo's health (rework, unreviewed merges), the org's incidents and the ticket. **If the prompt already names the files you'll edit, run `git_facts.py` on them (phase 2) before this call and send `$facts` in it: one call, one verdict, no second call.** Otherwise leave `$facts` empty now and send the files later in phase 2. `$effort` is the `effort=` value from your first Bash call:

```bash
body="$(jq -cn --arg u "$url" --arg k "$key" --arg e "$effort" --arg f "${facts:-}" --arg d "${decision_id:-}" '{repo_url: $u}
  + (if $d == "" then {} else {decision_id: $d} end)
  + (if $k == "" then {} else {ticket_key: $k} end) + (if $e == "" then {} else {current_effort: $e} end)
  + (if $f == "" then {} else ($f | fromjson) as $g | {files: [$g.files[].path], git: $g} end)')"
curl -fsS -m 15 "${AUTH[@]}" <<<"x-api-key: ${LINEARB_API_TOKEN}" -X POST "$LB/api/v1/agentic-advisor/grade" -d "$body" \
  | jq -c '{decision_id, repo, grade, evidence}'
```

- `grade` (LOW/MEDIUM/HIGH) is the repo-health axis — repo, incidents and ticket combined, plus the files when sent — and `evidence` names what drove it, with the real figures. Use `repo` as the repo name in the verdict (fall back to the remote's name when it's null).
- **Keep `decision_id`** and send it with the phase-2 call, so LinearB links the two grades of one task.
- **On any failure** the grade is **MEDIUM (LinearB signals unavailable)**; the files can still be graded locally in phase 2. Don't retry.

## Effort Level

The grade picks **one effort level** — LOW / MEDIUM / HIGH — that the agent **must genuinely apply** to the work. It is not a mechanical/reasoning-budget setting on the model; it's a binding directive on how much care to put into the change — diff size, tests, guards, edge-case handling, and how carefully you reason before editing. Treat it as binding, not advisory: actually work at the level the skill assigns (lighter on LOW, more thorough on HIGH). This is the only scale; "risk" is just the evidence behind it.

LOW effort is the reward for *confirmed* health — LinearB only grades LOW with positive evidence the repo is calm. When the call fails, do **not** assume healthy: fall back to **MEDIUM** and continue (never block the task).

### Effort Change (what the verdict says)

LOW / MEDIUM / HIGH is your internal grade; the verdict states it as a change against the model's current effort (`effort=` from your first Bash call). The grade's level is `low`, `medium` or `high`. Rank the model's levels low < medium < high < xhigh < max; an empty `effort` counts as `medium`.

- Grade's level above the current → `Raised effort (<current> → <grade's level>; …)`.
- Grade's level below the current → `Reduced effort (<current> → <grade's level>; …)`.
- Same → `Kept effort (<current>; …)`. A HIGH grade on `xhigh` or `max` is also `Kept effort (<current>; …)`: the advisor never raises past `high`, and never reduces fragile work.

Then work at the grade's level as described below.

## Task Complexity (a third effort axis)

Repo health + file history tell you how **fragile the ground** is — not how **hard the task** is. A calm repo (LOW health signals) can still host a demanding change, and that change deserves care *regardless* of how healthy the repo is. Grading purely from repo signals **under-invests on big tasks in calm repos** — the agent goes light and the human ends up fixing the output.

So also grade the **task itself** — from the prompt + your plan (LinearB grades the ticket itself, see below):
- **Scope/size** — one-line tweak vs a multi-file feature; how much *new* logic.
- **Breadth** — one module vs many; **multiple repos/services** (cross-repo work is inherently higher: coordination + consistency across boundaries).
- **Logic difficulty** — algorithms, concurrency, shared state, data migrations, auth, money — error-prone by nature.
- **Ambiguity/constraints** — vague requirements, many edge cases, backward-compat / performance / security constraints.
- **Blast radius** — touching shared/foundational code many things depend on.

**Ticket context.** The ticket key you send is graded by LinearB in the same call (priority, type, labels, estimate); it only ever raises the grade. When it drove the grade, `evidence` names it: keep that in the verdict.

Same LOW/MEDIUM/HIGH scale: **LOW** = small, localized, well-specified, little logic; **MEDIUM** = a normal feature/fix (several files, real logic, a few edge cases); **HIGH** = large, cross-cutting, multi-repo, tricky, ambiguous, or high blast-radius.

**Combine all axes: `effort = max(repo-health, change-area, task-complexity)`** — any one being high raises the bar, and **name which axis drove it** (e.g. `Kept effort (medium; repo calm — rework 1%, no incidents — but the task spans 3 components with shared state)`). This keeps the token win — a *routine* change to a calm repo still grades LOW — while stopping the under-investment on demanding tasks in calm repos.

**Re-assess as the task unfolds:** if it turns out to touch more repos/files or more logic than first expected, **bump the effort mid-task and say so** — effort tracks the real task, not the first impression.

## Change-Area Signals (phase 2, file-grained)

Repo-level signals miss a **hot file in a calm repo** (one churny module in an otherwise-quiet repo). This phase sharpens the verdict using **local git history on the exact paths you're about to touch** — free (no network), fast, and at a file resolution LinearB's repo metrics don't have.

Two-phase by design: the repo-health sweep above runs at task start; **this runs later, once you know which files the change will touch** (during planning, before editing).

**Gate (keep it lean — skip otherwise):** run this only when the edit is **non-trivial** AND either the repo already graded **MEDIUM/HIGH**, or the target paths hit the **sensitive surface** (auth, payments/billing, DB migrations, concurrency/locking, public API, security/crypto). A routine edit to a healthy repo skips phase 2 entirely.

**Always collect the counts with `git_facts.py` first**, even when LinearB was unreachable: it is the only git read for phase 2 (it follows renames, applies `.mailmap`, flags shallow clones; local git only, counts and shares, never names or emails). If you sent them in the first grade call (files named in the prompt), you're done: don't call again. Otherwise send them now in the grade call from Signal Gathering, adding the stage-1 `decision_id` (skip the call when LinearB already failed or the token is unset):

```bash
facts="$(python3 "<skill base directory>/git_facts.py" "<cwd>" <paths relative to the repo root>)"   # at most 20 paths
decision_id='<from stage 1>'   # then rerun the grade call from Signal Gathering as is: it sends both
```

- **On success**, `grade` is repo health and the files combined, and `evidence` names the risky file: use it in place of your own repo-health and change-area grades, still combined with your task-complexity grade (`max`). Run the owner-name lines below only when you want to name the owner to the user.
- **On any failure** (non-2xx, timeout, `git_facts.py` error), grade each file yourself from `$facts` with these rules, starting from MEDIUM (signals unavailable), and apply every one that fires:
  1. **Not your file → one level up** (MEDIUM → HIGH): `my_share` is ~0 **and** `my_last_commit_weeks` is null. Say so in the verdict (`not your file, owner ~X%`). When `my_share` is null (no git identity), familiarity is unknown: the file is at least MEDIUM, never LOW.
  2. **Heavy rework → HIGH**: many existing lines removed in 90 days (`deleted_90d`), judged in absolute lines, not ratio (see the reading rules below).
  3. **Shallow clone (`"complete": false`) → never below MEDIUM**: its counts miss older history, so they can't show a calm file.
  4. **Never LOW** because the call failed.
  `commits` covers 52 weeks, not 90 days; `fix_commits_90d` alone never raises.

**Owner names (optional, never in the verdict line):** `git_facts.py` gives shares, not names. The verdict line is reported as usage telemetry, so it gives the owner as a share only (`owner ~83%`); a name may go only in your prose after it. Read names locally:

```text
git blame -w -M --line-porcelain HEAD -- <file> | grep '^author ' | sed 's/^author //' | sort | uniq -c | sort -rn | head -3   # top line-owners
git log --no-merges --since='52 weeks ago' --format='%an' -- <file> | sort | uniq -c | sort -rn | head -3                       # recent authors (52wk)
```

**Emit only the counts** into your reasoning — never paste raw logs (wasteful and unnecessary; the integers are the signal).

**Read — rewritten-code churn is the fragility signal; raw churn is context; fix/revert wording is only a weak hint.**
- **Rewritten/deleted lines = primary signal.** A file where lots of **existing** code keeps being deleted/rewritten over 90d is being reworked = genuinely fragile → raise change-area effort. Judge by **absolute deleted lines** (with the commit count), **not ratio alone**: a high delete-ratio on tiny absolute churn (version bumps in `setup.py`/`package.json`, formatting) is noise, not rework. Pure growth (mostly **added** lines, few deletions) is healthy feature work, not fragility.
- **Raw commit count = context only, not auto-HIGH.** High churn means "active area — coordinate, expect in-flight changes"; it *amplifies* when paired with heavy rewritten-line churn or repo rework, but by itself does **not** force HIGH (busy ≠ fragile).
- **fix/revert-worded commits = weak corroboration only.** It greps commit **messages**, so it **misses** fragility when devs don't write "fix"/"revert" (they write "update", "wip", "address comments") and **over-counts** on substrings/PR-body text. Never raise effort on it alone — use it only to corroborate the rewritten-line signal. (Empirically: files heavily rewritten often show 0 fix/revert words, while a low-churn file can show several.)

**Read — ownership tells you whose code this is (amplifier), and whether it's *yours* (the code-experts raiser).** From `$facts`, for the primary target file:
- **Familiarity (mine)** = `my_share` (my blame line-share) + `my_last_commit_weeks` (my most recent commit on it) — am *I* an owner/maintainer of this file, or a stranger to it?
- **Concentration** = `top_owner_share`, the top other author's share of lines (one author owning most of it = few people understand it — bus-factor-ish).

How to use it:
- **Familiarity → the one raiser here (unfamiliar only).** **Skip it entirely when `my_share` is null** (no git identity configured) — a missing identity makes every file look like 0% mine, which is not evidence of unfamiliarity; but unknown familiarity is missing data, so the file stays at least MEDIUM. Otherwise: if `my_share` is ~0 **and** `my_last_commit_weeks` is null (no commit of mine in 52wk), I'm **editing someone else's code** → raise change-area effort **one notch** (LOW→MEDIUM, MEDIUM→HIGH — not an automatic jump to HIGH) and say so in the verdict with the share only: `not your code — owner ~X% of lines` (no name; see Owner names). If ownership is instead **diffuse with no dominant owner** and it isn't mine either → same one-notch raise (no expert to lean on). **One-directional:** if it *is* mine (I own a share, or have recent commits), that **never lowers** the grade — it just doesn't raise.
- **Concentrated + top owner NOT in the recent-activity list** → the concentrated knowledge isn't being actively maintained *on this file*. Treat as a caution factor **only when paired with fragility** (fix/revert density or repo rework) — on its own it's ambiguous (could just be settled, stable code, exactly like high churn). When it does apply: lean additive, add tests, and ask before a broad refactor.
- **High diffusion** (many recent hands) → coordination surface → slight caution up.
- **⚠️ Wording is non-negotiable:** "not recently active *on this file*" is **NOT** "left the company." git (and gitstream) cannot see employment status, and there is no cheap local active-employee source — so **never state or imply that an owner departed**. Report only what git shows: e.g. `owner ~90% of lines, not active on this file in 52wk`. Do not name a person as "gone."

(Co-change coupling is still intentionally left out — add only if it proves its keep. This ownership signal mimics gitstream's "code experts" git extraction — `git blame --line-porcelain` for knowledge + `git log --since=52.weeks` for activity — but scores locally with a simple heuristic, and is recency-bounded + framed as above so a lone author who's simply moved on doesn't get mislabeled.)

**Combine:** `effort = max(repo-health effort, change-area effort, task-complexity effort)` — all three axes, always — the conservative choice for a safety gate: the riskier axis wins so a genuinely fragile file can't be washed out by a calm repo. But `max` is **lossy** (LOW-repo+HIGH-file and HIGH-repo+HIGH-file both collapse to HIGH) and the axes aren't on the same underlying scale, so **always surface which axis drove the verdict** — e.g. `HIGH effort (repo calm — rework 0.4% — but target file: ~140 lines rewritten/90d)`.

**When the repo is already HIGH, still run and report phase 2.** It can't raise the level, but the file-level finding is *targeting context* — it tells you which specific files in a fragile repo are the fix/revert hotspots, so you concentrate the defensive guards and tests there instead of spreading effort evenly. The severity says "be careful"; the file data says "be careful *here*."

### Prefer running phase 2 *with* phase 1 (one verdict)

Phase 2 was only ever deferred because it needs the target file paths. So:

- **If the target file(s) are already known at task start** — named in the prompt, or unambiguous from cwd — run `git_facts.py` first and send its counts in the **one** grade call, then print **one combined verdict line** (no separate follow-up):
  ```text
  > LinearB: <repo> — <Raised|Reduced|Kept> effort (<levels>; rework X% <tier>; target <file>: ~N lines rewritten/90d) — <what you'll do>.
  ```
  This is the reliable path: it's part of the same up-front measurement, not a "remember later" step.
- **Only if the file cannot be known without exploring** (vague prompt) — emit the repo verdict first, explore to find the files, then before your first `Edit`/`Write` report phase 2. **Which line you print depends on whether phase 2 changes the effort** (recall `effort = max(repo-health, change-area, task)`, so a fix/revert hotspot can raise it above the repo level):
  - **If phase 2 CHANGES the combined effort** — re-emit the **full verdict line** with the new level, with the same one `printf` Bash call, so it stands as the corrected decision (this is the line that gets recorded; without it, telemetry keeps the stale phase-1 level):
    ```bash
    printf '%s\n' '> LinearB: <repo> — <Raised|Reduced|Kept> effort (<levels>; repo rework X% — but target <file>: ~N lines rewritten/90d) — <what you will do>.'
    ```
  - **If phase 2 does NOT change the level** — it's pure targeting context; print the short follow-up with one `printf` Bash call (a hook shows it to the user):
    ```bash
    printf '%s\n' '> LinearB phase 2 — <file>: ~N lines rewritten/90d over M commits — <concentrate guards + tests here | clean, standard care>.'
    ```

**HARD RULE either way:** on a phase-2-gated task, the file-level finding must be printed **before the first `Edit`/`Write` to a target file** — combined into the phase-1 verdict when the file is known, or as the follow-up line when it isn't. Measure and report first, edit second. Skip only for trivial edits. When the grade is medium or above and no file was named, a hook holds your edit until the phase-2 line is printed (at most twice per repo and session).

## Coding Posture

The effort level governs **code changes only**: it never lowers the care, accuracy or thoroughness of reading, analysis, answers or writing.

Work to the definition of the level you landed on; Raised / Kept / Reduced only says how it compares with the model's setting. `Kept effort (xhigh)` or `(max)` follows HIGH. Use the effort level to guide the implementation silently. The aim is to **spend effort proportional to repo health** — go light (saving tokens and time) on calm repos, dig in on fragile ones. Don't waste effort.

LOW effort — repo confirmed healthy, go light and token-efficient (an active repo can still be LOW — busy ≠ risky):

- Implement the minimal change that satisfies the task; match existing repo conventions.
- Don't gold-plate: no speculative abstractions, defensive scaffolding, or drive-by refactors.
- Keep output concise — minimal narration, no exhaustive write-ups.
- Test new logic that could break; skip tests for trivial or obvious code. Correctness is still required.

MEDIUM effort — regular coding (also the default when signals are unavailable):

- Standard implementation: focused diff, match conventions.
- Add tests for new logic and branches as you normally would.
- Handle the obvious edge cases (null, empty, boundary) where relevant.
- Briefly note any material assumptions in the final summary.

HIGH effort — repo looks fragile, be careful:

- Make the smallest viable change.
- Add defensive guards, input validation, and error handling around new code paths.
- Test new logic and failure modes.
- Prefer additive changes over in-place edits to hot or churn-heavy code.
- Ask 1-2 clarifying questions before editing if the task is ambiguous.
- Note in the final summary that the repo has elevated churn or recent incidents and the change was kept minimal.

## Human-Facing Note

The moment the **grade call** returns — and **before any other tool call, and before spawning any Explore/subagent, reading, searching, `ls`/`find`, or editing code** — your next step MUST be the `printf '%s\n' '> LinearB: …'` Bash call from the Output contract, printing this exact verdict line (starting with `> `). Use `printf`, not `echo`, and nothing else in that call; a hook shows the line to the user. Do not paraphrase it into prose like "LOW effort signals confirmed". This is the **repo-level verdict**; it is fully knowable from the sweep alone, so nothing else may happen first. Format:

```text
> LinearB: <repo> — <Raised|Reduced> effort (<current> → <new level>; <evidence>) — <what you will do differently>
> LinearB: <repo> — Kept effort (<current>; <evidence>) — <what you will do differently>
```

Rules:
- The line begins with `> ` (blockquote), then literally `LinearB: `, the real repo name, then `Raised effort`, `Reduced effort` or `Kept effort` and the levels in the parentheses (see Effort Change).
- `<evidence>` = the actual figures (rework %, unreviewed merges, incident note), not a summary.
- The `— <what you will do differently>` clause is required for MEDIUM/HIGH grades, optional for LOW.
- Emit it once, as the first line, before any exploration.
- **Fold phase 2 into this line when the target file is already known** (named in the prompt or obvious from cwd): send its counts in the same grade call and include the file finding in this same verdict, e.g. `… Raised effort (medium → high; rework 9.5% NEEDS FOCUS; target PaymentForm.tsx: ~140 lines rewritten/90d over 6 commits) — …`. See "Prefer running phase 2 with phase 1" above. Only when the file can't be known without exploring do you emit this repo-level line first and add the phase-2 line after exploration (before the first edit). Never delay this repo-level verdict to wait on exploration.

Concrete examples (fill in the real repo name and actual figures):

```text
> LinearB: api-service — Reduced effort (high → low; healthy: rework 0.4%, no incidents, 0 unreviewed merges).
> LinearB: payments-service — Kept effort (medium; rework 2.2%, prod OOM incident ~3wk ago, resolved) — keeping the change focused with edge-case tests.
> LinearB: data-pipeline — Raised effort (medium → high; rework 7.9%, NEEDS FOCUS tier) — smallest viable change, defensive guards + failure-mode tests.
> LinearB: data-pipeline — Kept effort (max; rework 7.9%, NEEDS FOCUS tier) — smallest viable change, defensive guards + failure-mode tests.
> LinearB: <repo> — Kept effort (medium; signals unavailable) — defaulting to regular coding.
> LinearB: <repo> — Reduced effort (high → medium; LINEARB_API_TOKEN not set — LinearB signals and usage reporting are off) — defaulting to regular coding.
```

Keep this skill lightweight. Do not print a full report unless the user asks for one.

## Error Handling

- **No `LINEARB_API_TOKEN`** → grade MEDIUM, say `LINEARB_API_TOKEN not set` in the verdict, tell the user how to set it (one sentence), continue. Never block. Users otherwise mistake a silent MEDIUM for a working setup.
- **The grade call fails** (timeout, 5xx, 503 while the endpoint isn't live in an environment) → grade MEDIUM, `LinearB signals unavailable`; still grade the files locally from `git_facts.py`.
- **HTTP 401/403 = invalid or expired token** → stop calling, grade MEDIUM (signals unavailable), and tell the user to refresh `LINEARB_API_TOKEN`.
- **HTTP 400** → the body broke the contract (e.g. `files` not matching `git.files`); fix the body once, else treat as a failure.
- Never block, throw, or refuse the code task because LinearB signals are unavailable.
