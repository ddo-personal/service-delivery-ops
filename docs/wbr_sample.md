# Weekly Business Review, as of 2026-07-06

## Headline

Jobs delivered as promised: 88.5% against a target of 85.0% (Amber), over 3,505 jobs judged in the last 28 days. Standards not Green: S1, S2, S3, S5, NS.

## Data

### Service standards

- S1 Claim lead time: 95.3% vs target 95.0%, Amber, error budget left 6.0%, burn rate 1.14× over the last 7 days. Owner: Supply / Pro Ops.
- S2 On-time completion: 94.2% vs target 92.0%, Amber, error budget left 26.9%, burn rate 0.61× over the last 7 days. Owner: Service Delivery.
- S3 Pro reliability: 2.3% vs target 3.0%, Amber, error budget left 24.6%, burn rate 0.65× over the last 7 days. Owner: Pro Ops.
- S4 Pro reschedules: 2.4% vs target 8.0%, Green, error budget left 69.9%, burn rate 0.26× over the last 7 days. Owner: Service Delivery.
- S5 Quality: 1.9% vs target 2.5%, Amber, error budget left 24.6%, burn rate 0.45× over the last 7 days. Owner: Support + Pro Ops.
- NS Delivered as promised (north star): 88.5% vs target 85.0%, Amber, error budget left 23.3%, burn rate 0.89× over the last 7 days. Owner: Service Delivery.

### Where misses concentrate (Monitoring findings)

- S3 in pro_id=PRO-0069: miss rate 20.5% vs 1.8% for other jobs (11.5×), over 88 jobs. Finding FND-S3-pro_id-PRO-0069.
- S1 in region=RGN-04: miss rate 24.9% vs 2.3% for other jobs (10.8×), over 382 jobs. Finding FND-S1-region-RGN-04.
- S1 in service_type=hedge_trim: miss rate 21.0% vs 3.7% for other jobs (5.7×), over 210 jobs. Finding FND-S1-service_type-hedge_trim.
- S1 in vertical=landscaping: miss rate 19.4% vs 3.5% for other jobs (5.6×), over 279 jobs. Finding FND-S1-vertical-landscaping.
- S2 in pro_id=PRO-0066: miss rate 16.7% vs 5.0% for other jobs (3.3×), over 126 jobs. Finding FND-S2-pro_id-PRO-0066.
- NS in region=RGN-04: miss rate 27.8% vs 9.4% for other jobs (3.0×), over 399 jobs. Finding FND-NS-region-RGN-04.
- 4 further findings are listed on the dashboard.

### Jobs at risk in the next days

- 46 open jobs are flagged at risk: R1 5, R2 27, R3 14. R1 unclaimed near the window, R2 Pro overbooked, R3 unreliable Pro, R4 region short of slots, W1 severe weather (watch).

### Actions this week

- Proposals: 1 made; 0 approved, 0 rejected, 1 waiting on /queue.
- Executed against the simulated world: 0 actions, spend $0.00; active policies 0.

### What we know works (randomized experiments)

- No experiment has read out yet (0 running). Until one does, every result from one-off actions or policies is observational.

### What failures cost (observational)

- Customers with a failed job kept booking at 60.0% over 60 days vs 89.8% without one (3.92× the churn). Observational, not causal.
- LTV at risk from 268 customers with a recent failure: $35,816.82 (LTV $448.47 per customer).

## Recommendation

- S3 in pro_id=PRO-0069 (20.5% misses vs 1.8%): diagnose it with the Analysis agent, then review the Pro's workload and reliability with Pro Ops; contact the Pro or cap their daily claims. Owner: Pro Ops.
- S1 in region=RGN-04 (24.9% misses vs 2.3%): diagnose it with the Analysis agent, then check regional Pro capacity and recruiting with Supply / Pro Ops, then decide incentives or recruiting. Owner: Supply / Pro Ops.
- S1 in service_type=hedge_trim (21.0% misses vs 3.7%): diagnose it with the Analysis agent, then review payout for the service type with Pricing; consider an incentive policy or experiment. Owner: Supply / Pro Ops.
- Prioritise RGN-04, which holds the most LTV at risk ($8,954.20): contact customers whose jobs failed recently, from the playbook, after approval.

## Plan to execute

- By 2026-07-07: owners of each standard not Green review its findings and diagnoses (service-standard SOP).
- By 2026-07-07: Service Delivery on-call clears the at-risk queue, 46 jobs flagged, approving or rejecting each option on /queue.
- By 2026-07-09: for the largest finding, approve an incentive policy or a randomized test, so the next review can say whether it works.
- By 2026-07-13: next review; report what was approved, executed and learned.

**Sources** (every number above, computed by code from the simulators' APIs):
- 2026-07-06: review date (simulated clock) · ops `simulated clock (marketplace /_sim/clock)` · as of 2026-07-06T07:00:00Z
- 95.3%: S1 Claim lead time, value (rolling window) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z · e.g. JOB-006815, JOB-006846, JOB-006847
- 95.0%: S1 Claim lead time, target · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 6.0%: S1 Claim lead time, error budget remaining · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 1.14×: S1 Claim lead time, 7-day burn rate (1.00× = on budget) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- Amber: S1 Claim lead time, RAG status · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 94.2%: S2 On-time completion, value (rolling window) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z · e.g. JOB-006073, JOB-006270, JOB-006284
- 92.0%: S2 On-time completion, target · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 26.9%: S2 On-time completion, error budget remaining · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 0.61×: S2 On-time completion, 7-day burn rate (1.00× = on budget) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- Amber: S2 On-time completion, RAG status · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 2.3%: S3 Pro reliability, value (rolling window) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z · e.g. JOB-006563, JOB-006764, JOB-006878
- 3.0%: S3 Pro reliability, target · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 24.6%: S3 Pro reliability, error budget remaining · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 0.65×: S3 Pro reliability, 7-day burn rate (1.00× = on budget) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- Amber: S3 Pro reliability, RAG status · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 2.4%: S4 Pro reschedules, value (rolling window) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z · e.g. JOB-006270, JOB-006284, JOB-006536
- 8.0%: S4 Pro reschedules, target · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 69.9%: S4 Pro reschedules, error budget remaining · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 0.26×: S4 Pro reschedules, 7-day burn rate (1.00× = on budget) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- Green: S4 Pro reschedules, RAG status · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 1.9%: S5 Quality, value (rolling window) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z · e.g. JOB-005196, JOB-005445, JOB-005595
- 2.5%: S5 Quality, target · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 24.6%: S5 Quality, error budget remaining · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 0.45×: S5 Quality, 7-day burn rate (1.00× = on budget) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- Amber: S5 Quality, RAG status · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 28: window length in days · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 88.5%: NS Delivered as promised (north star), value (rolling window) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z · e.g. JOB-005036, JOB-005196, JOB-005277
- 85.0%: NS Delivered as promised (north star), target · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 3,505: NS Delivered as promised (north star), jobs judged in window · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 23.3%: NS Delivered as promised (north star), error budget remaining · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 0.89×: NS Delivered as promised (north star), 7-day burn rate (1.00× = on budget) · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- Amber: NS Delivered as promised (north star), RAG status · marketplace `GET /v1/jobs + GET /v1/events` `{'window_days': 28}` · as of 2026-07-06T07:00:00Z
- 7: burn-rate window, days · ops `config/standards.yaml, ops/retention.py` · as of 2026-07-06T07:00:00Z
- 382: S1 jobs judged, region=RGN-04 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-006815, JOB-006846, JOB-006847
- 24.9%: S1 miss rate, region=RGN-04 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-006815, JOB-006846, JOB-006847
- 2.3%: S1 miss rate, other jobs · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 10.8×: S1 miss-rate ratio, region=RGN-04 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 279: S1 jobs judged, vertical=landscaping · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-006858, JOB-006967, JOB-007141
- 19.4%: S1 miss rate, vertical=landscaping · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-006858, JOB-006967, JOB-007141
- 3.5%: S1 miss rate, other jobs · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 5.6×: S1 miss-rate ratio, vertical=landscaping · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 210: S1 jobs judged, service_type=hedge_trim · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-006858, JOB-006967, JOB-007141
- 21.0%: S1 miss rate, service_type=hedge_trim · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-006858, JOB-006967, JOB-007141
- 3.7%: S1 miss rate, other jobs · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 5.7×: S1 miss-rate ratio, service_type=hedge_trim · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 126: S2 jobs judged, pro_id=PRO-0066 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-006845, JOB-007129, JOB-007271
- 16.7%: S2 miss rate, pro_id=PRO-0066 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-006845, JOB-007129, JOB-007271
- 5.0%: S2 miss rate, other jobs · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 3.3×: S2 miss-rate ratio, pro_id=PRO-0066 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 88: S3 jobs judged, pro_id=PRO-0069 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-007048, JOB-007179, JOB-007216
- 20.5%: S3 miss rate, pro_id=PRO-0069 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-007048, JOB-007179, JOB-007216
- 1.8%: S3 miss rate, other jobs · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 11.5×: S3 miss-rate ratio, pro_id=PRO-0069 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 399: NS jobs judged, region=RGN-04 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-005490, JOB-005507, JOB-005548
- 27.8%: NS miss rate, region=RGN-04 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z · e.g. JOB-005490, JOB-005507, JOB-005548
- 9.4%: NS miss rate, other jobs · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 3.0×: NS miss-rate ratio, region=RGN-04 · ops `monitoring (GET /v1/jobs, /v1/events, /v1/alerts, /v1/tickets)` · as of 2026-07-06T07:00:00Z
- 4: further findings not listed · ops `ops state (proposals, executions, policies)` · as of 2026-07-06T07:00:00Z
- 46: at-risk jobs matching the filter · ops `at-risk rules (GET /v1/jobs, /v1/availability, /v1/forecast)` `{'rule': None, 'region_id': None, 'scheduled_date': None}` · as of 2026-07-06T07:00:00Z
- 5: at-risk jobs flagged R1 · ops `at-risk rules (GET /v1/jobs, /v1/availability, /v1/forecast)` `{'rule': None, 'region_id': None, 'scheduled_date': None}` · as of 2026-07-06T07:00:00Z
- 27: at-risk jobs flagged R2 · ops `at-risk rules (GET /v1/jobs, /v1/availability, /v1/forecast)` `{'rule': None, 'region_id': None, 'scheduled_date': None}` · as of 2026-07-06T07:00:00Z
- 14: at-risk jobs flagged R3 · ops `at-risk rules (GET /v1/jobs, /v1/availability, /v1/forecast)` `{'rule': None, 'region_id': None, 'scheduled_date': None}` · as of 2026-07-06T07:00:00Z
- 1: proposals made in the last 7 days · ops `ops state (proposals, executions, policies)` · as of 2026-07-06T07:00:00Z
- 1: of those, still pending approval · ops `ops state (proposals, executions, policies)` · as of 2026-07-06T07:00:00Z
- 0: of those, approved · ops `ops state (proposals, executions, policies)` · as of 2026-07-06T07:00:00Z
- 0: of those, rejected · ops `ops state (proposals, executions, policies)` · as of 2026-07-06T07:00:00Z
- 0: simulated actions executed in the last 7 days · ops `ops state (proposals, executions, policies)` · as of 2026-07-06T07:00:00Z
- $0.00: incentive spend on executed actions, last 7 days · ops `ops state (proposals, executions, policies)` · as of 2026-07-06T07:00:00Z
- 0: active policies · ops `ops state (proposals, executions, policies)` · as of 2026-07-06T07:00:00Z
- 0: experiments still running · ops `ops state (proposals, executions, policies)` · as of 2026-07-06T07:00:00Z
- 60.0%: customer 60-day retention after a failed job · ops `GET /v1/customers + /v1/jobs + /v1/events` · as of 2026-07-06T07:00:00Z
- 89.8%: customer 60-day retention, no failed job · ops `GET /v1/customers + /v1/jobs + /v1/events` · as of 2026-07-06T07:00:00Z
- 3.92×: 60-day churn multiplier after a failed job · ops `GET /v1/customers + /v1/jobs + /v1/events` · as of 2026-07-06T07:00:00Z
- $448.47: customer LTV (contribution / monthly churn) · ops `GET /v1/customers + /v1/jobs + /v1/events` · as of 2026-07-06T07:00:00Z
- $35,816.82: LTV at risk from failures, last 28 days · ops `GET /v1/customers + /v1/jobs + /v1/events` · as of 2026-07-06T07:00:00Z
- 268: active customers with a failed job, last 28 days · ops `GET /v1/customers + /v1/jobs + /v1/events` · as of 2026-07-06T07:00:00Z
- $8,954.20: LTV at risk, RGN-04 · ops `GET /v1/customers + /v1/jobs + /v1/events` · as of 2026-07-06T07:00:00Z
- 60: retention follow-up, days · ops `config/standards.yaml, ops/retention.py` · as of 2026-07-06T07:00:00Z
- 2026-07-07: due date: next day · ops `simulated clock (marketplace /_sim/clock)` · as of 2026-07-06T07:00:00Z
- 2026-07-09: due date: in three days · ops `simulated clock (marketplace /_sim/clock)` · as of 2026-07-06T07:00:00Z
- 2026-07-13: due date: next review · ops `simulated clock (marketplace /_sim/clock)` · as of 2026-07-06T07:00:00Z
