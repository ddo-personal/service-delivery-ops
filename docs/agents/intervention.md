# Intervention agent

**Job:** for one at-risk job, or one accepted diagnosis from the Analysis agent, choose what to
propose: up to three code-built candidate interventions, or no action, each with a cited rationale.
Its choices go to the approval queue. It never acts, and nothing it picks runs until a named person
approves (Rule 2).

| | |
|---|---|
| Model | `claude-opus-5-5`, adaptive thinking, effort `high` (same settings as the Analysis agent, `config/agents.yaml`) |
| Surface | Messages API, manual tool-use loop with the verifier inside it (`ops/agents/runner.py`, shared with the Analysis agent) |
| Code | `ops/agents/intervention.py` (prompt, brief, schema, verifier, propose), `ops/candidates.py` (options), `ops/execution.py` (queue, approvals, policies), `ops/opsdb.py` (state, audit log) |
| Owner role | Service Delivery Operations lead (approves or rejects every proposal; owns policies and the kill switch) |

## How a decision is made

1. **Code builds the options** (`ops/candidates.py`, Rule 3). Every amount, budget, cap and count is
   computed and registered as a fact, and each simulated action is dry-run against the actions API.
   An option the API would refuse is never offered.
   - At-risk job: an incentive at the payout-gap amount (what brings the job's payout per standard
     hour up to the fleet median) and at the standard tiers (`config/playbook.yaml`), all within
     the per-job cap; a reassignment to a Pro with open slots that day; a message to the Pro or the
     customer; an ops task when the region is short of slots; no action.
   - Diagnosis: an incentive **policy** for the slice, sized from how many jobs per week were still
     unclaimed close to their window over the last four weeks; a weather-contact policy for a
     weather root cause; Pro outreach and a claim-cap task for a Pro slice; ops tasks (recruiting,
     pricing review) and any ops task the diagnosis recommended; an **experiment** (a randomized
     test of the incentive, customer contact or Pro outreach, sized by `ops/experiments.py`, marked
     when underpowered); no action.
2. **Claude chooses** among the options. It may first check context with read-only tools
   (`get_pro_profile`, `get_region_capacity`, `get_weather`, `get_service_economics`, `get_trend`,
   `sample_jobs`). It sees no raw amounts, only facts, and writes numbers only as `{F#}`
   placeholders.
3. **The verifier** (`verify_interventions`) rejects a draft that:
   - picks an unknown option, more than three, the same one twice, or no action with others;
   - has text that breaks the shared rules (`ops/verify.py`): an untraced number, an uncited claim,
     a claim that something already happened, an effectiveness claim, or an unknown id.

   Rejected drafts go back with the errors (max 2 retries), then the run is dropped.
4. **Code queues the choices** as proposals (`to_proposals`). A simulated action is dry-run again
   when proposed and once more when executed.

## Tiers and approvals

| Tier | What | On approval |
|---|---|---|
| T1 | One action on one job or Pro (`offer_incentive`, `contact_customer`, `contact_pro`, `reassign_job`) | Executed once against the simulated actions API, with the proposal id as approval and idempotency key |
| T2 | A policy with explicit caps: action type, eligibility (service type and/or region, hours before window), amount per job, weekly budget, max actions per week, expiry | Becomes an active policy; the policy runner acts on newly eligible jobs after each sync, inside its caps |
| T2 | An experiment: a pre-registered randomized test (`docs/experiments_and_retention.md`) | Spec hash written to the audit log; treatment units get the action automatically within the budget cap, control units nothing; readout and a recorded human decision |
| T0 | An ops task for a person (`recruit_pros`, `pricing_review`, `limit_pro_capacity`, `monitor`) | Assigned; code never executes it |

- Only a named person can approve, reject, pause, resume or kill. Agent and system actor names are
  refused.
- Hard limits for any policy are set in `config/playbook.yaml` (`policy_limits`): which action types
  may be policies, max amount per job, max weekly budget, max expiry, max actions per sync cycle. A
  policy outside them cannot be proposed.
- **Kill switch:** stops every execution at once and blocks approving actions and policies until a
  named person turns it off. Policies can also be paused or killed one by one; killed and expired
  are final.
- **Execution goes only to the simulator.** `ActionsClient.execute` refuses unless the actions
  service is marked `simulated: true` in `config/services.yaml` and the request carries an
  approval or policy id. The actions API refuses execution without one (403).
- **Audit log:** every proposal, approval, rejection, execution, failure, policy change and kill-switch
  change is written to an append-only, hash-chained log in SQLite (`ops_state/ops.sqlite3`,
  git-ignored). `/audit` verifies the chain; any edited or deleted entry breaks it. If the
  simulators are restarted (the world resets), the old file is kept, renamed `*.archived`, and a
  fresh log is started.

## What the simulated world does with an action

The actions simulator (`simulators/actions/`, `openapi/actions.yaml`) re-simulates only the
affected job's future, using the generator's own physics and the world's hidden response rules
(which the ops side cannot read). So an approved incentive, reassignment or message changes what
later happens to that job in the event feed, and the dashboard shows it after the next sync.
Whether an intervention works is measured later by experiments (phase 5), not assumed here.

## Modes

Same as the Analysis agent: `AGENT_MODE=replay` replays `recordings/intervention/...`, `offline` uses
the scripted stand-in (`FakeIntervener`, which picks the first real option and says it is a
stand-in), and `live` calls Claude and records the run. Each run adds its choices to the queue as
new proposals.

## Dashboard

- Overview, at-risk jobs: **Propose →** runs the agent for that job.
- Analysis page, accepted diagnosis: **Propose interventions →**.
- `/interventions/<subject>`: every option with its computed values and dry-run preview, the
  agent's picks with cited rationale, what was queued, and the verifier's draft log.
- `/queue`: pending proposals with rationale and evidence, approve or reject with your name and a
  note; decided history; executions.
- `/policies`: caps, this week's spend and remaining budget, expiry, pause, resume and kill, and the
  kill switch.
- `/audit`: the log, filterable by id, with the chain check.

## Known limits

- Candidate sizing rules (payout gap to the fleet median, 1.5 times weekly volume for budgets) are
  simple, written heuristics. They are not optimised.
- The policy runner acts at sync time, so a job that becomes eligible and is claimed between two
  syncs is skipped.
- Approver identity is a typed name (stored in a cookie for convenience). A real deployment would
  use single sign-on, roles per action type, and two-person approval above a threshold.
