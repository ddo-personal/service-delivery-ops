# Product walkthrough (about 10 minutes)

One end-to-end story: a standard slips, the system finds where and why, a person approves an intervention,
it runs in the simulated world, and a randomized test says whether it works. All data is
synthetic. Agents never act on their own.

## Before you start

```bash
.venv/bin/python -m launcher
```

- `AGENT_MODE=replay` (default) replays recorded, verified Claude runs.
- `AGENT_MODE=offline` runs the scripted stand-in, labelled as such on every page.
- `AGENT_MODE=live` calls Claude (billed).
- Open http://127.0.0.1:8000. The simulated clock starts at 2026-07-06 07:00 UTC.
- For a clean start, stop the launcher, delete `ops_state/ops.sqlite3`, then start it again.

## 1. The standard (1 min): Overview

- Six standards with target, 28-day value, error budget, burn rate and RAG. The north star is
  "delivered as promised".
- Point at an Amber card and its owner role. Targets and owners come from
  `docs/sop_service_standard.md`.
- *Say:* every number on the page is computed by code from the simulators' APIs; nothing is
  estimated by a model.

## 2. Where it is failing (1 min): Overview, findings and at-risk jobs

- Findings: S1 in one region at about 10× the rest; S3 concentrated in one Pro; S1 in one
  service type. These are generic detectors, with the same thresholds for every slice, written
  into each finding.
- At-risk jobs (R1–R4) for the next 3 days, flagged before they fail.

## 3. Why (2 min): finding → Analysis

- Open the region finding and run the Analysis agent.
- Show the hypotheses: supported, rejected (for example, weather is ruled out with the alert
  count) and inconclusive. Show the root cause, labelled observational, and the recommendations.
- Hover any number to see its source: metric, slice, endpoint and query, sample job ids.
- Open the verifier log: drafts rejected for an untraced number or an uncited claim, then fixed.
  Rule 4: max 2 retries, then the run is dropped.
- *Say:* the model selects and phrases; it never does arithmetic.

## 4. What to do (2 min): Propose interventions → `/queue`

- **Options:** code built them (payout-gap incentive, standard tiers, a capped policy, a
  randomized experiment, an ops task, no action). Each one is dry-run against the actions API.
- **Choice:** the Intervention agent picks with a cited rationale. Nothing has run.
- **Approval:** on `/queue`, type a name and approve one T1 incentive and the T2 experiment.
  Agent names cannot approve.
- **Execution:** the action runs against the simulated actions API with the proposal id as
  authority. Show `/audit` and its hash-chain check.

## 5. Did it work (2 min): advance the clock → Experiments, Effectiveness

- Press **+7 days** twice. Enrolment happens after each sync; treatment units get the action and
  control units nothing.
- `/experiments/<id>`: counts only until the readout (no peeking). Then show the lift, CI and
  p-value, and the pre-registered rule's recommendation. A person records the decision.
- `/effectiveness`: randomized results are kept apart from observational ones and never mixed.
- **Kill switch** (`/policies`): stops every execution and pauses enrolment.

## 6. What it costs (1 min): Retention, Weekly review

- `/retention`: churn after a failed job vs none, LTV, LTV at risk by region. Labelled
  observational.
- `/wbr`: the Weekly Business Review memo with data, recommendation and plan, written by code and
  checked by the same verifier.

## 7. Used by the team (1 min): Claude Code

In Claude Code in this repo, ask: *"Why is claim lead time down in RGN-04?"*

- The `service-delivery` skill (or the `root-cause` subagent) calls `ops.cli` tools, drafts with
  `{F#}` placeholders, and shows the verified answer with sources.
- Ask it to queue an option. It goes to `/queue`; it is not executed.

## 8. How we know it works (30 s): `eval/results/REPORT_dev.md`, `REPORT_holdout.md`

- Planted problems found, at-risk precision against what actually happened, experiment CIs
  against the true effect, retention estimates against the planted mechanics.
- Mention one weakness the eval found: the observational retention estimate understates the harm
  of a failure.

## If something goes wrong

| Symptom | Fix |
|---|---|
| "ops app not ready" | The replica is still syncing at start; wait a few seconds |
| Analysis page says no recording | `AGENT_MODE=replay` has no recording for this finding at this clock; use `offline`, or record a live run |
| Approve refused | The kill switch is on (banner at the top), or the name is an agent or system name |
| Odd state after many runs | Stop, delete `ops_state/ops.sqlite3`, restart |

## Screenshots

The README screenshots are taken with headless Chrome at 1440 px wide, on a fresh ops database:

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --hide-scrollbars \
  --window-size=1440,1500 --screenshot=docs/screenshots/overview.png http://127.0.0.1:8000/
```
