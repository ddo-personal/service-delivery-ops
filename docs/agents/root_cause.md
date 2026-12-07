# Analysis agent (root cause)

**Job:** take one Monitoring finding (a standard missing more often in a slice, or overall since a
week) and produce a cited diagnosis: hypotheses tested, the most likely root cause, and playbook
actions for a human to approve. It recommends. It never acts (Rule 2).

| | |
|---|---|
| Model | `claude-opus-5-5`, adaptive thinking, effort `high`, `max_tokens` 16000 (`config/agents.yaml`) |
| Surface | Messages API, manual tool-use loop (the verifier sits inside the loop) via the official `anthropic` SDK |
| Refusals | server-side fallback on (`server-side-fallback-2026-07-01`, `fallbacks: "default"`); a final refusal is recorded as `refused` |
| Caching | top-level automatic prompt caching; the system prompt and tool list are constant, volatile data goes in the first user message |
| Code | `ops/agents/analysis.py` (loop, brief, schema, CLI), `ops/agents/tools.py`, `ops/agents/llm.py`, `ops/verify.py` |
| Owner role | Service Delivery Analytics (reviews diagnoses), with approvals by the standard's owner |

## Inputs

- The finding, with each of its numbers registered as a fact: jobs, misses, miss rate, comparison
  rate, ratio, p/q, onset week, window, and detector thresholds.
- The playbook (`config/playbook.yaml`): the only actions it may recommend.
- Data only through tools. Tools read the ops replica, which is built only through the simulators'
  APIs. The agent never sees `data/` or `eval/` (`tests/test_isolation.py`).

## Tools (code computes every number)

| Tool | Answers |
|---|---|
| `get_standard_status` | Value vs target, error budget, burn, RAG, owner |
| `compare_slices` | Where misses concentrate on one dimension (ratio, binomial p) |
| `get_trend` | Weekly miss rate for all jobs or a slice, plus the change-point onset |
| `get_mix_adjusted` | Is the slice bad, or is its mix bad? (direct standardisation) |
| `get_pro_profile` | Workload vs stated capacity; drop, late and complaint rates vs fleet |
| `get_region_capacity` | Active Pros, capacity, demand, jobs per Pro by week; Pros lost; open slots ahead |
| `get_weather` | Severe-alert days, jobs excused, severe days forecast |
| `get_complaints` | Tickets per completed job by category vs rest |
| `get_service_economics` | Payout per standard hour, offer-to-claim time, S1 miss rate per service |
| `get_retention_impact` | Churn after a failed job vs none (observational) |
| `sample_jobs` | Event timelines of a few jobs |
| `submit_diagnosis` | Final output (strict schema), checked by the verifier |

Every number a tool returns is `{"fact": "F12", "display": "21.4%"}`. The registry keeps the
unrounded value, the kind, a label, and the source: service, endpoint, query, as-of time,
computation, and sample job ids.

## Output (`submit_diagnosis`)

`summary`, `hypotheses[]` (category, status supported/rejected/inconclusive), `root_cause`
(category, confidence, `evidence_type: observational`), `recommendations[]` (playbook action,
target id, priority), and `sample_job_ids`. Every text item carries `cites`. Numbers appear only as
`{F#}` placeholders and are rendered from the registry.

## Verifier (Rule 4), `ops/verify.py` `verify_diagnosis`

A diagnosis is rejected if it has any of these:
- a digit or number word outside a placeholder or known identifier;
- an unknown fact, or a placeholder not listed in `cites`;
- an item with no citation;
- a claim that an action happened;
- an effectiveness claim ("proven", "will reduce"...);
- an identifier no tool returned;
- an action outside the playbook, or a target of the wrong type;
- fewer than two hypotheses, or none rejected;
- a root cause not labelled observational.

Rejected drafts go back to the model with the errors. After 2 retries the run is **dropped**, and
nothing reaches the approval queue.

## Modes and recordings

- `AGENT_MODE=demo` (default): replays `recordings/analysis/<finding>__<as_of>.json`. Needs no key
  and costs nothing.
- `AGENT_MODE=fake`: a scripted offline stand-in that exercises tools, verifier and UI. Its text
  says it is a stand-in.
- `AGENT_MODE=live`: calls Claude. It costs Console credits, the CLI needs `--allow-spend`, and the
  run is recorded with model, settings, prompts, every turn, tool calls, drafts with verifier
  errors, facts, token usage and the cost estimate. A recording is refused if it contains anything
  secret-looking: API keys, bearer tokens, simulator tokens, or configured credential values.

```bash
.venv/bin/python -m ops.agents.analysis --list
.venv/bin/python -m ops.agents.analysis --finding FND-S1-region-RGN-04 --mode fake
.venv/bin/python -m ops.agents.analysis --finding FND-S1-region-RGN-04 --mode live --allow-spend
```

Dashboard: each finding links to `/analysis/<finding_id>`, which shows the diagnosis with hoverable
cited numbers, an evidence list per claim, the tool-call audit trail and the verifier's draft log.
An accepted diagnosis has a **Propose interventions →** button, which hands it to the Intervention
agent (`docs/agents/intervention.md`). Recommendations themselves are never executed.

## Known limits

- Evidence is observational. Effects of recommended actions are measured later by experiments
  (phase 5).
- Tools look at one rolling window (default 28 days) and weekly trends. They do not model
  interactions between causes.
- A live run's facts belong to the replica state at its `as_of`. Replays show that state, labelled.
