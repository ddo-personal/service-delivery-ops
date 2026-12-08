# Claude Code layer

Teammates can ask service-delivery questions in Claude Code ("why is on-time down in Eastfield?",
"what's at risk tomorrow?") and get answers in which every number is computed by code, cited to its
data, and checked by the same verifier the ops app's agents use.

| Piece | File | What it does |
|---|---|---|
| Skill | `.claude/skills/service-delivery/SKILL.md` | How to answer: start a session, call tools, draft with `{F#}` placeholders, verify, show the rendered answer and its sources; propose only when asked |
| Subagent | `.claude/agents/root-cause.md` | Mirrors the Analysis agent (`ops/agents/analysis.py`): at least two hypotheses, at least one rejected, an observational root cause, playbook recommendations |
| Subagent | `.claude/agents/intervention.md` | Mirrors the Intervention agent (`ops/agents/intervention.py`): chooses among code-built options from `get_candidates`; queues them only when asked |
| CLI | `ops/cli.py` | Thin HTTP client of the ops app: `session`, `tools`, `verify`, `diagnose`, `propose` |
| Server side | `ops/cli_tools.py`, `/api/cli/*` in `ops/web/app.py` | Sessions with their own fact registry; the agent tools plus `list_findings`, `list_at_risk`, `get_retention_summary`, `list_experiments`, `get_candidates`; free-text verification |

## How it works

```
Claude Code ──bash──▶ ops.cli ──HTTP──▶ ops app /api/cli/* ──▶ tools on the replica ──▶ simulators' APIs
                                                │
                                   fact registry per session (F1, F2, …)
```

1. `ops.cli session new` creates a session in the ops app. It holds a fact registry, the same kind
   the API agents use. Sessions are kept in memory (the newest 50). After an app restart the CLI
   starts a new one and says earlier fact ids are gone.
2. `ops.cli tools <name> k=v` runs a tool. Every number comes back as
   `{"fact": "F12", "display": "21.4%"}` with a label and a source: metric, slice, endpoint and
   query, and sample job ids.
3. Claude drafts the answer in markdown with `{F12}` placeholders.
4. `ops.cli verify draft.md` splits the draft into claims (each bullet and each paragraph; headings
   are checked for numbers but need no citation). It then runs the shared checks
   (`ops/verify.py`). A claim is rejected when it has:
   - an untraced number or number word;
   - an unknown fact;
   - no citation;
   - a claim that an action happened;
   - an effectiveness claim;
   - an id no tool returned.

   On success it prints the rendered answer and a **Sources** list (exit 0). On failure it prints
   the errors (exit 1). The skill allows 2 retries, then the answer is dropped.
5. `ops.cli diagnose FND-… --file dx.json --model <model>` submits a diagnosis in the Analysis
   agent's structured shape (summary, hypotheses, root cause, recommendations), with the session's
   `{F#}` placeholders.
   - The server checks it with the same `verify_diagnosis` the app's Analysis agent uses
     (`ops/claude_code_runs.py`).
   - Rule 4 is enforced server side: after 2 rejected retries the diagnosis is dropped for that
     session.
   - An accepted diagnosis is saved as a recording under `recordings/analysis/`, labelled as a Claude
     Code run with the model named. `AGENT_MODE=replay` shows it on `/analysis/<finding>`. Claude Code
     reports no token usage, so the recording carries no cost.
6. `ops.cli propose C2 --who "<name>" --rationale-file why.md` queues one code-built option from
   `get_candidates`.
   - The rationale is verified as above.
   - It must also cite that option's own amount, weekly budget or per-arm sample size, and no fact
     that belongs only to another option. This catches a rationale that quotes the wrong option's
     numbers, which existence checks alone would pass. The API agent applies the same rule.
   - The proposal is attributed to `claude_code (<name>)` and waits on `/queue`. Only a named person
     can approve it, and it executes only against the simulated world (Rule 2).

## Example

```bash
.venv/bin/python -m ops.cli session new
.venv/bin/python -m ops.cli tools list_at_risk rule=R1
.venv/bin/python -m ops.cli tools get_candidates job_id=JOB-010561
.venv/bin/python -m ops.cli verify draft.md
```

`draft.md`:

```markdown
- JOB-010561 is still unclaimed {F9} before its window.
- An incentive of {F11} would raise its payout to {F12}.
```

## Limits

- **In interactive Claude Code, the verifier is a required step, not a hard gate.** The skill tells
  Claude to verify every answer and to show only the rendered, verified text. But nothing stops a
  session from skipping `verify` or editing text after it. The ops app's agents run the verifier
  inside their tool loop (`ops/agents/runner.py`), where it is enforced. The CLI path has two hard
  gates: `diagnose`, which verifies on the server before anything is recorded, and `propose`, which
  verifies the rationale and refuses to queue it otherwise.
- A session's facts live in the ops app's memory and are lost when it restarts.
- The CLI has no authentication beyond the ops app being on localhost. A real deployment would put it
  behind single sign-on and pass the user's identity instead of a typed `--who`.
- Not built: an MCP server exposing the same tools (the stretch goal). The CLI's HTTP endpoints are
  the natural base for one.

## Tests

`tests/test_cli.py` drives the real CLI against the ops app in-process (no network, no model). It
covers:

- claim splitting;
- tools returning facts;
- verify accepting a cited draft and rejecting an uncited or untraced one;
- propose rejecting a rationale with another option's amount, a missing amount citation, or an
  untraced number, and queueing a correct one as pending;
- a missing person or unknown option;
- replacing a lost session.
