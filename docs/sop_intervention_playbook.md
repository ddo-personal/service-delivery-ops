# SOP: Intervention playbook

**Purpose:** what Service Delivery may do when a job is at risk or a standard slips, who approves
it, and the limits it runs within. The machine-readable copy is `config/playbook.yaml`. Agents may
recommend only these actions (the verifier rejects anything else). This implementation executes only
against the simulated world.

**Accountable owner:** Head of Service Delivery. Pricing is consulted on incentive spend.

## 1. Actions

| Action | Kind | Target | Tiers | Use when |
|---|---|---|---|---|
| `offer_incentive` | simulated action | job | T1, T2 | A job is unclaimed close to its window, especially when its payout per hour is below the fleet median |
| `contact_customer` | simulated action | job | T1, T2 | A job is at risk or a severe-weather day is forecast: offer a new date before it fails |
| `contact_pro` | simulated action | Pro | T1 | A Pro shows a pattern (drops, overbooking, quality) |
| `reassign_job` | simulated action | job | T1 | A claimed job sits with an overbooked or unreliable Pro, and another Pro has open slots |
| `limit_pro_capacity` | ops task | Pro | T0 | A Pro repeatedly books above stated capacity |
| `pricing_review` | ops task | service type | T0 | A service type goes unclaimed everywhere because its payout is low |
| `recruit_pros` | ops task | region | T0 | A region is short of supply for several weeks |
| `monitor` | ops task | any | T0 | Weather or service mix explains the finding; no intervention warranted |

**Tiers:**
- **T0:** a task for a person. Code never executes it.
- **T1:** a named person approves that one action. Code then executes it once, against the
  simulated actions API.
- **T2:** a named person approves a written **policy** with explicit caps. Code then executes
  matching actions within those caps until the budget, the expiry or the kill switch stops it.

## 2. Hard limits for any policy

From `config/playbook.yaml`; a proposal outside them is refused before it reaches the queue.

| Limit | Value |
|---|---|
| Action types allowed as policies | `offer_incentive`, `contact_customer` |
| Max amount per job | $30 |
| Max weekly budget | $1,500 |
| Max expiry | 28 days |
| Max actions per policy per sync cycle | 25 |

Every policy also states its eligibility (service type and/or region, hours before the window),
amount per job, weekly budget, max actions per week and expiry.

## 3. Procedure

1. **Options are built by code** (`ops/candidates.py`). Every amount, budget and sample size is
   computed and dry-run against the actions API. An option the API would refuse is never offered.
2. **The Intervention agent chooses** up to three options, or no action, with a cited rationale.
   The verifier checks it. The agent never acts.
3. **A named person decides** on `/queue`: approve or reject, with a note. Agent and system names
   cannot approve.
4. **Code executes** approved T1 actions and active T2 policies against the simulator, with the
   approval or policy id as authority. The actions API refuses execution without one.
5. **Everything is logged.** Every proposal, approval, rejection, execution and policy change goes
   to the hash-chained audit log (`/audit`).

## 4. Proving it works

- An action's effect is not assumed. Use an **experiment** (T2) when it matters whether an action
  works: a pre-registered randomized test sized by code, read out by a written rule. A named person
  records ship, iterate or stop.
- Approved one-off actions and policies are reported separately as **observational** (matched
  comparisons), never as proven. See `docs/experiments_and_retention.md`.

## 5. Kill switch

`/policies` has a kill switch that stops every execution at once and blocks approving actions and
policies until a named person turns it off. Experiments pause enrolment in both arms. Policies can
also be paused or killed one at a time; killed and expired are final.

## 6. Escalation

| Situation | Escalate to |
|---|---|
| Spend would exceed a policy's weekly budget | Policy stops at its cap; the owner decides whether to propose a new policy |
| A guardrail metric gets significantly worse in an experiment | Experiment owner and Head of Service Delivery; recommendation is not "ship" |
| Unexpected or repeated execution failures | Turn on the kill switch, then investigate in `/audit` |
| A cause outside Service Delivery (pricing, recruiting) | The owner in the RACI (`docs/sop_service_standard.md` §5), as an ops task |
