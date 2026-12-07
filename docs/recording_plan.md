# Recording plan

Two kinds of recording: **agent run recordings** (JSON, replayed by `AGENT_MODE=demo`) and a
**screen recording** of the demo (`docs/demo_script.md`).

## 1. Agent run recordings (needs Console credits)

The live runs are not recorded yet. They wait on Console credits.

1. Put the key in `.env` (git-ignored). Never in a command line, a recording or a commit:
   `ANTHROPIC_API_KEY=...`, or sign in with `ant auth login`.
2. **Measure the cost first.** Run one seed with a cap:
   ```bash
   .venv/bin/python -m eval.score_agents --mode live --seeds 1 --max-runs 8
   ```
   It prints the cost per run. Decide on the full dev set (seeds 1–20) and the one hold-out live
   run from that number.
3. **Record the demo story.** With `AGENT_MODE=live`, start the launcher and run the Analysis
   agent on the demo findings (region, Pro, service type), then the Intervention agent on each
   accepted diagnosis. Each run is saved under `recordings/` with model, date, settings, drafts,
   verifier errors, tool calls, facts, usage and cost.
4. **Check before committing a recording:**
   - the status is accepted;
   - no verifier errors are left;
   - the file holds no key or token (`grep -ri "sk-ant\|api_key" recordings/` returns nothing).
5. Switch back to `AGENT_MODE=demo`. The dashboard replays the recordings, labelled with the model
   and date.

## 2. Screen recording

| Setting | Value |
|---|---|
| Length | 8–10 minutes, following `docs/demo_script.md`, one take per section |
| Window | Browser at 1440×900, dashboard only; terminal only for the launcher and the Claude Code section |
| Mode | `AGENT_MODE=demo` (recorded live runs), fresh `ops_state/` |
| Captions | Section titles from the script; say "synthetic data" in the first 10 seconds |
| Never on screen | `.env`, API keys, account pages, notifications, any real company or person |

**Shot list**
1. Launcher start (terminal), then Overview.
2. Findings and at-risk jobs.
3. Analysis page: hypotheses, source popovers, verifier log.
4. Interventions → `/queue` → approve with a name → `/audit` chain check.
5. +7 days twice → experiment readout → decision.
6. Effectiveness, retention, weekly review.
7. Claude Code: one question answered with sources; one option queued.
8. Eval reports.

## 3. Screenshots for the README

The current set in `docs/screenshots/` was taken with headless Chrome at 1440 px wide, on a scratch
ops database, with the offline stand-in agents. To retake one:

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --hide-scrollbars \
  --window-size=1440,1500 --screenshot=docs/screenshots/overview.png http://127.0.0.1:8000/
```

Retake them after the live recordings, so the Analysis screenshot shows a Claude run rather than
the offline stand-in.
