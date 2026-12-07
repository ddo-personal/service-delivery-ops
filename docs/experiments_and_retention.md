# Experiments, effectiveness and retention

How the system decides whether an intervention works (Rule 5) and what failures cost (outcome KPIs).
Every number below is computed by code; the model never estimates any of it.

## Experiments (`ops/experiments.py`, `config/experiments.yaml`)

**Lifecycle**

1. **Design.** Code sizes the test from the replica's history:
   - baseline: the primary metric for units like the eligible ones over the last 28 days, or all
     history if fewer than 30 units;
   - sample size per arm (two-proportion power calculation for job units, difference in means for
     Pro units; alpha 0.05, power 0.8, a minimum detectable effect per design);
   - expected enrolment per week, enrolment days (capped at 14);
   - a treatment budget cap: the units it can actually enrol, plus 25%.

   A design that cannot reach its sample size in time is marked **underpowered** on the page and
   in the proposal.
2. **Approval and pre-registration.** The design goes to the approval queue as a T2 proposal, from
   the Experiments page or the Intervention agent. Only a named person can approve it. On approval
   the full spec and its SHA-256 hash are written to the audit log. The readout uses only that
   stored spec.
3. **Enrolment** (after each sync):
   - each newly eligible unit is assigned by `sha256(seed : experiment id : unit id)`, 50/50;
   - treatment units get the action, executed against the simulated actions API with the
     experiment id as authority; control units get nothing;
   - a unit is enrolled once, in one experiment, and only if no action has touched it;
   - policies skip enrolled jobs, so the control arm stays untreated;
   - the kill switch pauses enrolment in both arms (to keep them balanced);
   - enrolment ends at the sample size, the end date, or the budget cap.
4. **Readout.** It runs once every enrolled unit's outcome is known, or the wait limit passes.
   Before that, the page shows counts only, never effects, so there is no peeking. The method:
   - intent-to-treat: units whose action could not run stay in the treatment arm;
   - difference in means, with a Welch standard error, normal 95% CI and two-sided p-value;
   - the same for each guardrail;
   - cost per treated unit.
5. **Recommendation, by the pre-registered rule:**
   - **ship** when the primary moved the intended way (p < alpha) and no guardrail is significantly
     worse;
   - **stop** when the primary is significantly worse, or the CI rules out an effect as large as the
     MDE;
   - **iterate** otherwise, including no variation in either arm.
6. **Decision.** A named person records ship, iterate or stop. Shipping would be a separate
   policy proposal.

**Designs**

| Action | Unit | Primary metric | Guardrail | Eligible |
|---|---|---|---|---|
| `offer_incentive` | job | S1 claimed 24 h before window | north star | unclaimed, 26 to 50 h before the window |
| `contact_customer` | job | cancelled by the customer (lower is better) | north star | severe weather forecast on the job's date, 12 to 72 h ahead |
| `reassign_job` | job | S2 on time | S5 quality | claimed by a Pro booked above capacity that day, with another Pro free, 12 to 50 h ahead |
| `contact_pro` | Pro | share of the Pro's jobs dropped, next 14 days | Pro's on-time share | Pros at or above the fleet drop rate, at least 10 judged jobs |

Outcomes reuse the standards' per-job judgement (`ops/standards.py`), so maturity rules are the
same as on the dashboard. Jobs cancelled by the customer are not judged on S2, S5 or the north
star, so they leave those metrics.

**Known limits**
- Job-level tests need weeks of eligible flow. Many designs are underpowered at the default scope,
  and the page says so before approval.
- A normal approximation is used for every metric. It is weak when an arm has very few events.
- There is one randomization per unit and no stratification. Pro-level tests enrol all eligible
  Pros at once.

## Effectiveness (`ops/effectiveness.py`)

- **Proven**: experiments that have read out, with lift, CI, p-value, recommendation and the
  recorded decision. Labelled randomized.
- **Observational**: approved one-off actions and policy runs (not experiments). Each treated job is
  compared with up to 20 untreated jobs that match it:
  - the same service type, and the same region when at least 5 are available;
  - a window within 7 days;
  - the same condition at the same lead time (for example, still unclaimed that many hours before
    their window).

  It reports the treated rate, the comparator rate and the difference. It is labelled
  observational and never called proven: who was treated was chosen, so selection can explain a
  difference.

## Retention and LTV (`ops/retention.py`)

- **Customer 60-day retention**: customers who had a failed job (a north-star miss) vs those whose
  jobs all met the standard.
  - Index date: the first failure, or the first judged job.
  - Only customers indexed at least 60 days ago are counted, so everyone has full follow-up.
  - The page shows rates with Wilson 95% CIs, the difference with a CI and p-value, and the
    churn multiplier.
- **Pro 60-day retention**: Pros in the bottom quartile of payout per standard hour (over their
  first 28 days of jobs) vs the rest.
- **LTV**: contribution per customer-month (price minus Pro payout minus incentives, completed jobs,
  last 90 days) divided by the monthly churn rate. The expected lifetime is capped at 60 months.
- **LTV at risk**: active customers with a failed job in the last 28 days × the excess 60-day churn
  after a failure × LTV, by region.

All of it is observational: customers with failures, or Pros with low pay, may differ in other ways.
Owner role: Service Delivery with Retention (outcome KPIs in the proposal's KPI table).
