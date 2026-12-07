# Evaluation

How the system is graded against planted problems it cannot see. The results are in
`eval/results/REPORT_dev.md` (dev seeds) and, once run, `eval/results/REPORT_holdout.md`. Both are
generated from the scorers' JSON files, so the numbers are not copied by hand.

## Isolation

- The answer key, plant checks and scorers live in `eval/`. The generator's hidden physics lives in
  `data/world_private/`. `ops/` never imports or reads either (`tests/test_isolation.py`).
- The scorers import `ops` and drive it exactly as the app does: the simulators' APIs, the replica,
  the engine. They compare what ops estimated with the generator's ground truth.
- Detectors and estimators are generic. Nothing in `ops/` or `config/` was tuned to a planted
  answer. When a score is poor, the report shows it.

## Seeds

- **Dev seeds 1-20:** plant locations, Pros and regions vary by seed. Run as often as needed:
  `.venv/bin/python -m eval.run_all`.
- **Hold-out seeds 1001-1005:** run once, at the end: `.venv/bin/python -m eval.run_all --holdout`.
  - Each scorer refuses hold-out seeds without `--holdout`.
  - Each scorer refuses a second hold-out run (`eval/results/holdout_runs.json` logs it).
  - Results are recorded as they come out.

## What is scored

| Area | Scorer | Graded against |
|---|---|---|
| Plants exist | `eval/verify_plants.py` | An independent recomputation from the raw files that each plant and trap is visible |
| Monitoring | `eval/score_detection.py` | Answer key: right standard, dimension and entity; onset within 1 week (and within -1 to +2 weeks, since outcomes are judged after the fact); traps not reported; false findings |
| At-risk | `eval/score_at_risk.py` | What actually happened. Jobs flagged at "now" are followed 14 days with no action, and north-star failures are counted. Precision, recall and lift for all rules vs a claim-only baseline (R1) |
| Experiments | `eval/score_experiments.py` | The true effect, by counterfactual replay (below): sign, CI coverage, the planted null not shipped |
| Retention | `eval/score_retention.py` | The planted churn mechanics: true causal churn multiplier and excess churn for the same cohort; LTV at risk with the true excess |
| Agents | `eval/score_agents.py` | Root-cause category vs the plant; traps handled; verifier acceptance, retries, errors left (must be 0); picks queued inside playbook and caps; picks fit the cause; experiment specs valid |

### Counterfactual replay (experiments)

The generated world is exactly what happens when no one acts. The scorer works in three steps:

1. It has the ops code design all four experiments at the default scope.
2. It approves them inside its own temporary simulated world, as "eval harness (stand-in approver)",
   standing in for the human. This approval exists only in the evaluation; the app never
   auto-approves.
3. It lets the experiment runner enrol, treat and read out, a day at a time.

It then reloads the untouched world at the same clock and reads each treated unit's metric there.
The true effect on the treated is the mean difference. Control units should read the same in both
worlds; the share that do is reported. A share below 100% means one unit's treatment changed
another's outcome. That is interference: for example, a nudged Pro changes which jobs other Pros
get.

### Retention truth

Base churn applies only to recurring customers (weekly hazard *w*). Each customer-visible failure
adds a churn chance *P*. For each customer in the ops "failed" cohort, the scorer computes two
60-day churn probabilities, using the generator's own failure count *k*:

- with their failures: 1 - (1-w)^(60/7) (1-P)^k;
- without them: 1 - (1-w)^(60/7).

The ops estimate compares the failed group with other customers. So it also carries selection, and
the report shows the recurring-plan share of each group. A gap between estimate and truth is the
expected weakness of an observational estimate. It is reported and not corrected.

## Agents: offline vs live

- `--mode offline` runs the scripted stand-in agents. It costs nothing and checks only the mechanics:
  - the loop, tools and verifier;
  - zero errors left in accepted output;
  - picks queued inside the playbook and caps.

  The stand-in never names a cause, so its root-cause and fit scores say nothing about Claude.
- `--mode live` runs Claude (`claude-opus-5-5`) and is billed.
  - It refuses to run without `--max-runs`, and it prints the measured cost.
  - Measure on one seed first (`--seeds 1 --max-runs 8`), then run the dev set and the hold-out once.

### Recording live runs for replay

`AGENT_MODE=replay` (the default) replays recorded Claude runs, so the dashboard works without a key.

1. Credentials: `ant auth login`, or `ANTHROPIC_API_KEY` in `.env` (git-ignored). Never in a command
   line, a recording or a commit.
2. With `AGENT_MODE=live`, start the launcher and run the Analysis agent on the current findings,
   then the Intervention agent on each accepted diagnosis. Each run is saved under `recordings/`
   with model, date, settings, drafts, verifier errors, tool calls, facts, usage and cost.
3. Before committing a recording: its status is accepted, no verifier errors are left, and
   `grep -ri "sk-ant\|api_key" recordings/` returns nothing. The recorder also redacts key patterns.
4. Switch back to `AGENT_MODE=replay`. Pages label replayed runs with the model and date.

## Known limits

- **Truth is the simulator's, not the world's.** The scores show that the methods recover what was
  planted, under the simulator's assumptions.
- **Few hold-out seeds.** Five, so hold-out rates move in steps of 20%.
- **Experiment scope.** Experiments run at the default scope, one world at a time. Many designs are
  underpowered there, and the design says so before approval. Coverage is judged on the ones that
  read out.
- **Pro retention definitions differ.** The Pro-retention plant is defined on total 28-day earnings.
  The ops measure is payout per standard hour over a Pro's first 28 days, so they measure related
  but different groups.
