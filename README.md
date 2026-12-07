# Service Delivery Ops

[![tests](https://github.com/ddo-personal/service-delivery-ops/actions/workflows/tests.yml/badge.svg)](https://github.com/ddo-personal/service-delivery-ops/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)

## In one minute

- **Problem.** On a home-services marketplace, a booked job that is not delivered as promised costs
  the customer, and often the customer's future bookings. Ops teams find out late, guess at the
  cause, and rarely know which fix actually works.
- **What this is.** An end-to-end Service Delivery operating system:
  - a written service standard with owners and targets;
  - monitoring over five simulated source systems;
  - Claude agents that diagnose root causes and propose interventions, with every number checked
    by a verifier;
  - human approval with caps, a kill switch and a hash-chained audit log;
  - execution against a simulated world;
  - randomized experiments, retention cost, and a weekly business review.
- **Evidence.** Scored against planted ground truth on hold-out seeds, run once
  ([report](eval/results/REPORT_holdout.md)):
  - planted overloaded-Pro and under-priced-service problems found on 5 of 5 seeds;
  - at-risk rules caught 30% of upcoming failures, against 9% for a claim-only baseline;
  - the incentive experiment's confidence interval covered the true effect on 5 of 5 seeds;
  - a planted no-effect intervention was never shipped.
  - The evaluation also found a real weakness: the observational retention estimate understates
    churn after a failure (2.89x estimated vs 5.50x true), and the report says so.
- **Tour.** [Screenshots](#screenshots) · [10-minute walkthrough](docs/walkthrough.md) ·
  [Architecture](docs/architecture.md) · [Capability map](docs/capabilities.md)

## Overview

An AI-first Service Delivery operating system for a **fictional** two-sided home-services
marketplace. Customers book outdoor jobs, and independent Pros claim and complete them. The
system:
- writes down the service standard;
- measures adherence to it;
- finds where and why it slips;
- proposes interventions that a person approves;
- executes them in a simulated world;
- proves with randomized tests whether they work.

It is motivated by service delivery at on-demand home-services marketplaces in general.
**All data is synthetic**, generated from a seed. No real company,
customer or Pro data is used, and nothing is ever sent to a real person or system.

## What it does

| | |
|---|---|
| **Standard** | Six standards (claim lead time, on-time, Pro reliability, reschedules, quality, and a north star: *delivered as promised*), each with a target, an error budget and an owner role. [SOP](docs/sop_service_standard.md) |
| **Measure** | Simulated marketplace, dispatch, weather, CRM and actions APIs (OpenAPI, auth, pagination, faults). The ops app reads them only through clients and computes every standard on matured outcomes. |
| **Detect** | A Monitoring agent (code) runs generic slice detectors and at-risk rules for jobs about to fail. |
| **Diagnose** | An Analysis agent (Claude) investigates with tools. It must keep at least two hypotheses and reject at least one, and it labels the root cause observational. |
| **Act** | An Intervention agent (Claude) chooses among code-built options: incentives, reassignment, customer or Pro contact, capped policies, experiments, ops tasks. **A named person approves every action.** Approved actions execute only against the simulator. [Playbook](docs/sop_intervention_playbook.md) |
| **Prove** | Pre-registered randomized experiments with a written decision rule. Randomized and observational evidence are never mixed. [Method](docs/experiments_and_retention.md) |
| **Cost** | Customer and Pro retention after failures, LTV, and LTV at risk by region. |
| **Report** | A Weekly Business Review memo with data, recommendation and plan, written by code. [Sample](docs/wbr_sample.md) |
| **Team use** | A Claude Code skill and subagents answer questions with verified, cited numbers. [Claude Code layer](docs/claude_code.md) |

## Screenshots

Simulated clock 2026-07-06. The Analysis and Intervention pages show the scripted offline
stand-in (`AGENT_MODE=offline`); replayed Claude runs use the same pages.

| | |
|---|---|
| ![Overview: standards, findings, at-risk jobs](docs/screenshots/overview.png) | ![Analysis: hypotheses, cited evidence, verifier log](docs/screenshots/analysis.png) |
| **Overview:** six standards with error budgets and owners, Monitoring findings, at-risk jobs | **Analysis:** hypotheses (one rejected), observational root cause, tool calls, verifier result |
| ![Approval queue](docs/screenshots/queue.png) | ![Weekly Business Review](docs/screenshots/weekly_review.png) |
| **Approvals:** a code-built option with a dry-run preview, waiting for a named person | **Weekly review:** data, recommendation and plan, every number a cited fact |

More: [intervention options](docs/screenshots/intervention.png), [experiments](docs/screenshots/experiments.png),
[retention](docs/screenshots/retention.png).

## How the AI is kept honest

- **Code computes every number.** Tools return facts (`F12` = "24.9%", with its source). The model
  writes `{F12}`, never a digit, and the renderer fills in the value.
- **A verifier checks every output** before anyone sees it. It rejects:
  - an untraced number or an uncited claim;
  - an action outside the playbook or a policy's caps;
  - a claim that something already happened;
  - an effectiveness claim without a randomized test.

  Rejected drafts are retried with the errors (max 2), then dropped.
- **Humans authorize every action.** Agents propose. A named person approves one action, or a
  written policy with explicit caps (amount per job, weekly budget, expiry), and there is a kill
  switch. Every step goes to a hash-chained audit log. The actions client refuses to execute
  against anything but a simulator, and the repo has no production-enable path.
- **Evaluation the system cannot see.** Planted problems, true effects and the answer key live in
  `eval/` and `data/world_private/`. A test forbids `ops/` from reading them.

## Results

Scored by code against each seed's answer key and the generator's ground truth:
[dev seeds 1–20](eval/results/REPORT_dev.md), [hold-out seeds 1001–1005, run once](eval/results/REPORT_holdout.md).
[Method](docs/evaluation.md).

- Monitoring finds the planted overloaded-Pro and under-priced-service problems on every seed. It
  misses the regional capacity loss on some seeds, and planted start dates are often detected late.
- The at-risk rules catch about three times as many future failures as a claim-only baseline, at lower
  precision.
- Experiment readouts mostly bracket the true effect. The planted no-effect intervention was never
  shipped.
- **Weakness found:** the observational retention estimate understates the churn a failure
  causes, so LTV at risk is understated. The report shows the gap; nothing was tuned to close it.
- Agent mechanics (loop, verifier, queue, caps) are scored offline: every accepted output had zero
  verifier errors. Scoring Claude's root-cause and intervention accuracy uses the same harness in
  live mode (`eval.score_agents --mode live`); those scored runs are pending.

## Run it

Python 3.12.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m launcher          # 5 simulators + ops app; open http://127.0.0.1:8000
```

| Task | Command |
|---|---|
| Tests (no key, no cost) | `.venv/bin/python -m pytest` |
| Regenerate data | `.venv/bin/python -m datagen.generate --seed 1` |
| Evaluation (dev seeds) | `.venv/bin/python -m eval.run_all` |
| Weekly review memo | `.venv/bin/python -m ops.wbr` |
| Ask from Claude Code | Open this repo in Claude Code: "what's at risk tomorrow?" |

**Agent modes** (`AGENT_MODE` in `.env`, copied from `.env.example`):
- `replay` (default) replays recorded, verified Claude runs;
- `offline` is a labelled, scripted stand-in (used by the tests and CI);
- `live` calls Claude (`claude-opus-5-5`) and is billed: run `ant auth login`, or set
  `ANTHROPIC_API_KEY` in `.env`, which is git-ignored.

## Limits

- **Simulated truth.** Truth is the simulator's. The scores show the methods recover what was
  planted, under the simulator's assumptions.
- **Live agent accuracy not yet scored.** The harness is built and the offline mechanics are scored;
  the scored live Claude runs are pending. See [Evaluation](docs/evaluation.md).
- **Verifier in Claude Code.** In interactive Claude Code, the verifier is a required step in the
  skill, not a hard gate. The app's agents and the CLI's `propose` enforce it; a chat session
  could skip `verify`.
- **Approver identity.** It is a typed name. A real deployment needs single sign-on, roles per
  action type, and two-person approval above a threshold.
- **Experiment scale.** Many experiment designs are underpowered at the default scope, and the
  design says so before approval.
- **Pro-pay retention.** The Pro-pay retention effect is not detected: the ops measure and the
  planted mechanism define "low pay" differently.

## How it was built

- **Design.** Built in eight phases from a written design ([proposal](docs/PROPOSAL.md)): data model
  and planted problems first, then simulators and clients, standards and monitoring, the agents and
  verifier, approvals and execution, experiments and retention, evaluation, and docs.
- **Rules before code.** A short rule set ([CLAUDE.md](CLAUDE.md)) fixed the non-negotiables up
  front: synthetic data only, humans authorize every action, code computes every number, every
  claim cites its data, and "proven" means a randomized test. The code and tests enforce them:
  - the verifier;
  - the approval checks in the actions client;
  - an isolation test that keeps `ops/` away from the answer key.
- **AI-assisted engineering.** I set the scope, the rules and the evaluation design, and reviewed
  each phase. Most of the code was written with [Claude Code](https://claude.com/claude-code) as
  pair programmer. The same repo ships a Claude Code skill and subagents for the ops team
  ([Claude Code layer](docs/claude_code.md)).
- **Honest evaluation.** Planted answers stay out of the system's reach, dev seeds 1–20 were used
  for development, and hold-out seeds 1001–1005 were run once and recorded as they came out.

## Docs

- [Architecture](docs/architecture.md)
- [Service standard SOP and RACI](docs/sop_service_standard.md)
- [Intervention playbook SOP](docs/sop_intervention_playbook.md)
- [Agents](docs/agents/)
- [Experiments and retention](docs/experiments_and_retention.md)
- [Evaluation](docs/evaluation.md)
- [Claude Code layer](docs/claude_code.md)
- [Weekly review sample](docs/wbr_sample.md)
- [Product walkthrough](docs/walkthrough.md)
- [Capability map](docs/capabilities.md)
- [Design proposal](docs/PROPOSAL.md)

## License

[MIT](LICENSE). The data is synthetic; any resemblance to a real company, customer or Pro is
coincidental.
