---
name: service-delivery
description: Answer service-delivery questions about the simulated home-services marketplace with cited, verified numbers. Use for questions like "why is on-time down in Eastfield?", "what's at risk tomorrow?", "how are our experiments doing?", "what does a failed job cost us in retention?", or "what could we do about JOB-…?". Every number comes from the ops tools and every answer is checked by `ops.cli verify` before it is shown.
---

# Service delivery questions

You answer questions about the marketplace's service delivery by calling the ops tools through the
CLI. The ops app runs the tools on its replica of the simulators' APIs and returns every number as a
**fact** (`{"fact": "F12", "display": "21.4%"}`) with its source. You then draft an answer that uses
`{F12}` placeholders, and the verifier checks it and renders it. All data is synthetic.

The rules in `CLAUDE.md` apply here: code computes every number, every claim cites its data,
"proven" only for randomized tests, and humans authorize every action.

## 1. Make sure the ops app is running

```bash
.venv/bin/python -m ops.cli tools list
```

If it says it cannot reach the ops app, tell the user, then start everything in the background
(`.venv/bin/python -m launcher`, with `run_in_background`) and wait until `tools list` works.

## 2. Start a session

```bash
.venv/bin/python -m ops.cli session new
```

A session holds the fact registry: fact ids are valid only in the session that produced them. Start a
new one for each new question. If a command prints that the app restarted, earlier fact ids are gone:
rerun the tools you need.

## 3. Call tools

```bash
.venv/bin/python -m ops.cli tools <name> key=value ...
```

| Question | Start with |
|---|---|
| What is wrong right now? How are the standards doing? | `list_findings`, `get_standard_status standard=S2` |
| Why is a standard down in a region, service or Pro? | `compare_slices`, `get_trend`, `get_mix_adjusted`, then `get_region_capacity`, `get_weather`, `get_pro_profile`, `get_service_economics`, `get_complaints`, `sample_jobs` |
| What is at risk tomorrow / this week? | `list_at_risk` (optional `rule=R1`, `region_id=RGN-..`, `scheduled_date=YYYY-MM-DD`) |
| What could we do about a job or finding? | `get_candidates job_id=JOB-..` or `get_candidates finding_id=FND-..` |
| Did an intervention work? | `list_experiments` (randomized) |
| What do failures cost? | `get_retention_summary`, `get_retention_impact` |

For a "why" question, use the `root-cause` subagent (`.claude/agents/root-cause.md`), or follow its
method yourself: at least two explanations, test each, and reject at least one with evidence.

Read each fact's **label** in the tool output, and cite a fact only for what its label says it is. A
correct-looking number cited from the wrong fact still renders as the wrong number.

## 4. Draft the answer with placeholders

Write the answer to a file in the scratchpad, as markdown:

- Write every number, percentage, date, count and money amount only as a placeholder: `{F12}`. Never
  type digits or number words ("doubled", "three times", "half"). Never calculate or estimate. If you
  need a number no tool gave you, call a tool or describe it in words.
- Every bullet and paragraph must cite at least one fact. Headings are exempt.
- Write ids (JOB-, PRO-, RGN-, FND-, standard codes like S2) only if a tool returned them.
- Say "observational" for anything not from a randomized experiment. Say "proven" only for an
  experiment readout. Never say an action will fix something.
- Never say an action was taken, sent or approved. You do not act. Recommendations are for a human
  to approve.

## 5. Verify, always

```bash
.venv/bin/python -m ops.cli verify /path/to/draft.md
```

- Exit code 0: it prints the answer with the values filled in and a **Sources** list (metric, value,
  slice, endpoint and query, sample job ids). Show the user exactly that.
- Exit code 1: the verifier rejected the draft and lists the errors. Fix exactly those and verify
  again. After **2** failed retries, drop the answer: tell the user it could not be verified and what
  failed. Do not show the unverified draft.
- Never write the final answer without a passing `verify`, and never edit the rendered text after it
  passes. Never change the verifier to make a draft pass.

## 6. Proposing an action (only when asked)

Only if the user asks to queue an action, propose one of the code-built options from
`get_candidates`:

```bash
.venv/bin/python -m ops.cli propose C2 --who "<the user's name>" --rationale-file /path/to/why.md --priority this_week
```

- Ask for the user's name for `--who` if you don't know it. Never invent one.
- The rationale follows the same rules as an answer. It must cite the option's own amount, budget or
  sample-size facts, and no other option's.
- This only queues the proposal. Nothing runs until a named person approves it on `/queue` in the
  ops app (http://127.0.0.1:8000/queue), and then only against the simulated world. Say so.
- Never approve, reject or execute anything yourself.

## Known limit

In interactive Claude Code, the verifier is a required step in this skill, not a hard gate: nothing
stops a session from skipping it. The agents in the ops app (`ops/agents/`) run the verifier inside
their loop, and there it is enforced.
