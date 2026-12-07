# SOP: Service standard

**Purpose:** what "delivered as promised" means for this marketplace, how it is measured, who owns
each part, and what happens when a standard slips. The machine-readable copy is
`config/standards.yaml`; keep the two in sync. All data is synthetic.

**Applies to:** every job booked through the marketplace, in every vertical (lawn care,
landscaping, seasonal clean-up) and delivery model (independent 1099 Pros, the W-2 crew pilot).

**Accountable owner of this SOP:** Head of Service Delivery. Changes to a target are a documented
decision by that owner, with Supply / Pro Ops and Support consulted.

## 1. The standards

Each standard is measured over a 28-day rolling window, on jobs whose outcome is known (the
maturity rule in §3). The error budget is what the target allows to fail. For example, a 95%
target allows 5% of jobs to miss.

| Code | Standard | Definition | Target | Owner role |
|---|---|---|---|---|
| S1 | Claim lead time | Jobs claimed by a Pro at least 24 h before the promised window starts | ≥ 95% | Supply / Pro Ops |
| S2 | On-time completion | Claimed jobs completed on the promised date (weather-excused days excluded) | ≥ 92% | Service Delivery |
| S3 | Pro reliability | Claimed jobs dropped (cancelled) by the Pro after claiming | ≤ 3% | Pro Ops |
| S4 | Pro reschedules | Jobs rescheduled by the Pro, excluding weather-excused days | ≤ 8% | Service Delivery |
| S5 | Quality | Completed jobs with a quality complaint within 7 days | ≤ 2.5% | Support + Pro Ops |
| NS | **Delivered as promised** (north star) | Completed on the promised date (or weather-excused) with no quality complaint, among jobs not cancelled by the customer | ≥ 85% | Service Delivery |

**Outcome KPIs** (tracked, not targeted yet; owner Service Delivery with Retention):
- customer 60-day retention after a failed job vs after none;
- Pro 60-day retention, low payout vs the rest;
- LTV at risk from recent failures.

See `docs/experiments_and_retention.md` for how they are computed. They are observational.

## 2. Baseline vs target

A target is a documented decision by the SOP owner, not a statistic. In this synthetic world the
early weeks run better than target; the planted problems (supply loss, an unreliable Pro, an
overloaded Pro, an under-priced service) then wear the error budgets down. A real team would set
targets from its own baseline, then raise them as the system improves. The table below is generated from the ops app's API by `scripts/sop_tables.py`; do not edit it by
hand. It shows two values:
- **Baseline:** the first four weeks of history.
- **Current:** the latest 28-day value, with its RAG status.

<!-- generated:baselines:start -->
As of 2026-07-06T07:00:00Z (simulated clock, seed 1). Weekly baseline window: 2026-04-13 to 2026-05-04 (week ending).

| Code | Target | Baseline (first 4 weeks) | Current (28 days) | RAG | Error budget left |
|---|---|---|---|---|---|
| S1 | ≥ 95.0% | 99.6% | 95.3% | Amber | 6.0% |
| S2 | ≥ 92.0% | 95.4% | 94.2% | Amber | 26.9% |
| S3 | ≤ 3.0% | 1.7% | 2.3% | Amber | 24.6% |
| S4 | ≤ 8.0% | 2.5% | 2.4% | Green | 69.9% |
| S5 | ≤ 2.5% | 1.6% | 1.9% | Amber | 24.6% |
| NS | ≥ 85.0% | 93.9% | 88.5% | Amber | 23.3% |
<!-- generated:baselines:end -->

## 3. Measurement rules

- **Maturity.** A job counts only when its outcome is known:
  - S1: at the claim cut-off.
  - S2, S3, S4: the day after the promised date.
  - S5 and the north star: 7 days after completion, so complaints have time to arrive.
- **Weather excusal.** On a day with a severe weather alert in the job's region, S2, S4 and
  north-star misses are excused. Those jobs leave the denominator. Excusal is decided from the
  weather vendor's recorded alerts, not by a person.
- **Customer cancellations** are not service failures. Those jobs leave S2, S5 and the north star.
- **RAG:**

  | Status | Rule |
  |---|---|
  | Green | more than 50% of the error budget left and the 7-day burn rate at most 1× |
  | Amber | 0–50% of the budget left, or burn above 1× |
  | Red | budget exhausted, or burn at least 2× |

  The burn rate is the last 7 days' miss rate divided by the allowed miss rate.
- **Slices.** Every standard is also computed per region, Pro, service type, vertical and
  delivery model. The detectors (`config/detection.yaml`) use the same rule for every slice, and
  their thresholds are written into each finding.

## 4. When a standard slips

| Trigger | Within | Who | What |
|---|---|---|---|
| Standard turns Amber | next business day | Owner role of the standard | Open the Monitoring finding, run the Analysis agent, review the diagnosis |
| Standard turns Red | same day | Owner role + Head of Service Delivery | As above, plus decide interventions from the playbook (`docs/sop_intervention_playbook.md`) |
| Detector finding on a slice (region, Pro, service) | next business day | Owner role of the standard | Diagnosis; accept or reject it on the Analysis page with a note |
| At-risk job (R1–R4) | before the claim cut-off | Service Delivery on-call | Run the Intervention agent; approve or reject its options on `/queue` |
| Severe weather forecast (W1) | 48 h before | Service Delivery on-call | Consider customer contact; no Pro or region action for weather |

Every diagnosis states its owner role. Every recommendation is approved or rejected by a named
person. Agents never act on their own, and execution is only against the simulated world in this
implementation.

## 5. RACI for the handoffs

R = responsible, A = accountable, C = consulted, I = informed.

| Activity / failure mode | Service Delivery | Supply / Pro Ops | Support | Pricing | Retention |
|---|---|---|---|---|---|
| Set and change targets (this SOP) | A/R | C | C | C | I |
| Unclaimed jobs, regional supply gaps (S1, R1, R4) | A | R | I | C | I |
| Pro drops and reschedules (S3, S4, R3) | A | R | I | | I |
| Overbooked Pros (R2) | A/R | R | I | | |
| Late completion (S2) | A/R | C | I | | I |
| Quality complaints (S5) | A | R | R | | I |
| Payout too low for a service type | C | C | | A/R | I |
| Weather days (excusal, customer contact) | A/R | I | R | | I |
| Approving interventions, policies and experiments | A/R | C | C | C (incentive spend) | I |
| Kill switch | A/R | I | I | I | I |
| Retention and LTV at risk | R | I | C | I | A |
| Weekly Business Review | A/R | C | C | C | C |

## 6. Review cadence

- **Daily:** at-risk queue and approvals (Service Delivery on-call).
- **Weekly:** Weekly Business Review (`python -m ops.wbr`, or `/wbr` on the dashboard). It covers
  standards, findings, actions taken, experiment readouts and the plan for next week.
- **Quarterly:** targets reviewed against the baseline and outcome KPIs. Any change is recorded
  in this document's history.
