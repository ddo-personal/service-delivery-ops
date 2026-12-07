# Job description → this repo

How the work in this repo maps to what service-delivery roles at on-demand home-services
marketplaces typically ask for. Everything runs on synthetic data in a simulated world.

| The role asks for | Where it shows | Files |
|---|---|---|
| Define the standard for completion rates and speed | Six standards with targets, error budgets, owners and a north star; baseline vs current | `docs/sop_service_standard.md`, `config/standards.yaml` |
| Measure adherence | Standards computed on matured outcomes, 28-day windows, burn rates, RAG, slices by region, Pro, service, vertical and delivery model | `ops/outcomes.py`, `ops/standards.py`, `ops/engine.py`, Overview |
| Build the agents and pipelines | Monitoring (code), Analysis and Intervention (Claude, tool-use loops); event-feed replica over five simulated systems | `ops/monitoring.py`, `ops/agents/`, `ops/replica.py`, `simulators/` |
| Processes, incentives, real-time interventions | Intervention playbook with tiers; at-risk rules before failures; code-built incentives sized to the payout gap; capped policies | `docs/sop_intervention_playbook.md`, `config/playbook.yaml`, `ops/at_risk.py`, `ops/candidates.py` |
| Tested with Pros and customers, proven to lift results | Pre-registered randomized experiments with an intent-to-treat readout; graded against the planted true effect by counterfactual replay | `ops/experiments.py`, `eval/score_experiments.py`, `docs/experiments_and_retention.md` |
| Clear SOPs | Service-standard SOP with escalation and RACI; intervention-playbook SOP | `docs/sop_service_standard.md`, `docs/sop_intervention_playbook.md` |
| Retention and LTV | Customer and Pro 60-day retention after failures, LTV, LTV at risk by region; graded against the planted churn mechanics | `ops/retention.py`, `/retention`, `eval/score_retention.py` |
| Untangle handoffs, owners and KPIs | Owner role on every KPI, finding and diagnosis; RACI across Service Delivery, Supply / Pro Ops, Support, Pricing, Retention | SOP §5, `config/standards.yaml` |
| Recommendation through execution | Approve → execute (simulated) → measure; hash-chained audit log | `ops/execution.py`, `ops/opsdb.py`, `/queue`, `/audit` |
| Heavily automated system with guardrails | Autonomy tiers T0/T1/T2, policy caps and budgets, kill switch, verifier, execution only against a simulator | `ops/verify.py`, `ops/execution.py`, `/policies` |
| Tools in daily use by others, built on Claude Code | Skill and subagents that answer with verified, cited numbers; CLI | `.claude/`, `ops/cli.py`, `docs/claude_code.md` |
| Agents, evals, context engineering, guardrails | Fact registry and `{F#}` placeholders; verifier with retries; agent definitions; eval suite with dev and once-only hold-out seeds | `ops/facts.py`, `docs/agents/`, `eval/`, `docs/evaluation.md` |
| Data, a recommendation and a plan for the COO | Weekly Business Review memo, code-written and verified | `ops/wbr.py`, `/wbr`, `docs/wbr_sample.md` |
| Multiple verticals and delivery models (1099 / W-2) | Vertical and delivery model in the data model, slicing and detectors; W-2 crew pilot region | `datagen/generate.py`, `config/detection.yaml` |
| Integrations with real systems | Typed clients against OpenAPI specs, auth, pagination, retries; swapping a simulator for a real system is a config change | `ops/clients/`, `openapi/`, `config/services.yaml`, `tests/test_contracts.py` |
