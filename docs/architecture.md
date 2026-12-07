# Architecture

A fictional two-sided home-services marketplace, simulated behind real-looking APIs. On top of it
sits a Service Delivery operating system that reads only through those APIs. All data is
synthetic (`datagen/generate.py`, seeded).

```mermaid
flowchart TB
  subgraph SIM["Simulators: one per external system (own port, OpenAPI spec, bearer auth, cursor pagination, seeded latency and faults, shared clock)"]
    MK["marketplace :8101<br/>jobs, offers, claims, events, payouts"]
    DI["dispatch :8102<br/>availability, workload"]
    WE["weather :8103<br/>forecast, history, alerts"]
    CR["crm :8104<br/>support tickets"]
    AC["actions :8105<br/>dry-run + execute<br/>simulated world only"]
    WORLD[("world store<br/>data/synthetic +<br/>data/world_private")]
    MK --- WORLD
    DI --- WORLD
    WE --- WORLD
    CR --- WORLD
    AC --- WORLD
  end

  subgraph OPS["ops app :8000"]
    CL["API clients<br/>retries, backoff, pagination"]
    REP["replica<br/>event-feed sync"]
    ENG["engine<br/>outcomes → standards, budgets, RAG"]
    MON["Monitoring agent (code)<br/>slice detectors, at-risk rules"]
    AN["Analysis agent (Claude)<br/>tools → facts F# → diagnosis"]
    IV["Intervention agent (Claude)<br/>chooses code-built options"]
    VER{{"verifier<br/>untraced numbers, citations,<br/>playbook, caps, action claims"}}
    Q["approval queue<br/>named human approves"]
    EX["executor<br/>T1 actions, T2 policies,<br/>experiments, kill switch"]
    DB[("SQLite ops state<br/>hash-chained audit log")]
    XP["experiments, effectiveness,<br/>retention / LTV, WBR"]
    UI["dashboard"]
  end

  subgraph CC["Claude Code layer"]
    SK["skill: service-delivery"]
    SA["subagents: root-cause, intervention"]
    CLI["ops.cli → /api/cli/*"]
  end

  EVAL["eval/: answer key + scorers<br/>(nothing in ops reads it)"]

  MK & DI & WE & CR -->|HTTP, read only| CL
  CL --> REP --> ENG --> MON --> AN --> VER
  MON -->|at-risk job| IV
  AN -->|accepted diagnosis| IV --> VER
  VER -->|accepted| Q --> EX
  EX -->|approval / policy id| AC
  EX --- DB
  ENG --> XP --> UI
  Q --- UI
  SK & SA --> CLI --> ENG
  EVAL -.->|drives ops through the same APIs,<br/>compares with ground truth| OPS
```

## Layers

| Layer | Code | What it does |
|---|---|---|
| World | `datagen/generate.py`, `simulators/world/` | Generates 13 weeks of history plus 4 weeks of future: customers book, jobs are priced and offered, Pros claim and complete, weather happens, customers and Pros churn. Planted problems (P1–P5) and traps (T1–T2) are drawn per seed. Hidden physics (Pro latent rates, true action effects) stays in `data/world_private/`. |
| Simulators | `simulators/*/app.py`, `openapi/*.yaml` | One FastAPI service per external system, serving only what exists at the simulated clock's "now". Simulation controls under `/_sim/*` are excluded from the specs. The actions simulator re-simulates an affected job's future when an approved action executes. |
| Integration | `ops/clients/`, `ops/replica.py`, `ops/sources.py` | Typed clients with retries and backoff; a replica kept current from the marketplace event feed. Swapping a simulator for a real system is a change to `config/services.yaml` (base URL, token env var), not to code. |
| Measurement | `ops/outcomes.py`, `ops/standards.py`, `ops/engine.py` | Folds events into per-job outcomes, judges each standard once the outcome is known, and computes 28-day values, error budgets, burn rates and RAG. |
| Monitoring | `ops/monitoring.py`, `ops/at_risk.py` | Generic detectors: slice concentration and level shifts, with thresholds in `config/detection.yaml`. At-risk rules R1–R4 and the W1 watch flag. No model. |
| Agents | `ops/agents/` | Analysis and Intervention agents: Claude via the `anthropic` SDK in a manual tool-use loop, with the verifier inside the loop (max 2 retries, then dropped). Modes: `replay` replays recordings, `offline` is a scripted stand-in, `live` calls Claude. |
| Guardrails | `ops/facts.py`, `ops/verify.py`, `ops/execution.py`, `ops/opsdb.py` | **Fact registry:** every number a tool returns is a fact `F#` with its source. **Verifier:** rejects untraced numbers, uncited claims, actions outside the playbook or caps, and claims that something happened. **Executor:** refuses execution without a named human's approval or an approved policy, and only against a service marked `simulated: true`. Audit log: hash-chained. |
| Proof | `ops/experiments.py`, `ops/effectiveness.py`, `ops/retention.py` | Pre-registered randomized experiments with seeded assignment and an intent-to-treat readout. Effectiveness keeps proven and observational evidence apart. Retention, LTV and LTV at risk. |
| Reporting | `ops/web/`, `ops/wbr.py` | Dashboard pages and the Weekly Business Review memo. |
| Claude Code | `.claude/`, `ops/cli.py`, `ops/cli_tools.py` | A skill and two subagents that call the same tools through a CLI and verify every answer (`docs/claude_code.md`). |
| Evaluation | `eval/` | Scores every layer against the answer key and the generator's ground truth, on dev seeds 1–20 and hold-out seeds 1001–1005 run once (`docs/evaluation.md`). |

## Rules the architecture enforces

- **Read only through APIs.** `ops/` never reads `data/`, `eval/` or `data/world_private/`
  (`tests/test_isolation.py`).
- **Code computes every number.** Agents see facts, write `{F#}` placeholders, and the
  renderer fills in the values.
- **Humans authorize every action.** No code path approves on an agent's behalf: agent and system
  actor names are refused. The actions API itself refuses execution without an approval or policy
  id.
- **Simulated world only.** `ActionsClient.execute` refuses unless the target service is marked
  `simulated: true`. The repo contains no production-enable path.
- **Contracts.** Every simulator has an OpenAPI spec; contract tests check the clients against
  them.

## Running it

```bash
.venv/bin/python -m launcher
```

That starts the five simulators and the ops app in one process, on separate ports, sharing one
simulated clock. The dashboard is at http://127.0.0.1:8000.
