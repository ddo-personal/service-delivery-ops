"""Weekly Business Review: a memo in the COO format of data, recommendation and plan to execute.

Code writes every sentence from templates with {F#} placeholders. The numbers come from the same
fact-registering tools the agents use, so each is cited to its source. The memo is checked by the
same verifier as agent output before it is rendered (ops.cli_tools.verify_text). No model is
involved.

  .venv/bin/python -m ops.wbr [--out docs/wbr_sample.md]   (needs the ops app running)
  dashboard: /wbr
"""

import argparse
from collections import Counter
from datetime import datetime, timedelta
from typing import Optional

from ops import cli_tools, config, retention
from ops.agents.tools import ToolContext, get_standard_status

TS = "%Y-%m-%dT%H:%M:%SZ"
NEXT_STEP = {   # by finding dimension: the next step and who owns it (SOP §4 and RACI)
    "region": "check regional Pro capacity and recruiting with Supply / Pro Ops, then decide incentives or recruiting",
    "pro_id": "review the Pro's workload and reliability with Pro Ops; contact the Pro or cap their daily claims",
    "service_type": "review payout for the service type with Pricing; consider an incentive policy or experiment",
    "vertical": "check which service types in the vertical drive it before acting on the whole vertical",
    "delivery_model": "compare delivery models with Supply / Pro Ops before changing either",
}
MAX_FINDINGS = 6


class WbrError(Exception):
    pass


def build(engine, db=None) -> dict:
    """Return {"markdown": draft with placeholders, "rendered": verified memo, "sources": [...]}."""
    ctx = ToolContext(engine)
    reg = ctx.reg
    now = engine.now
    src = cli_tools._src(ctx, "ops state (proposals, executions, policies)", "ops.wbr counts")
    src_cfg = cli_tools._src(ctx, "config/standards.yaml, ops/retention.py", "configured window")
    src_clock = cli_tools._src(ctx, "simulated clock (marketplace /_sim/clock)", "now, plus days for due dates")
    stds = config.standards()["standards"]
    asof = reg.ref(now.strftime("%Y-%m-%d"), "date", "review date (simulated clock)", src_clock)
    L = [f"# Weekly Business Review, as of {{{asof['fact']}}}", ""]

    # ------------------------------------------------------------------ headline
    status = {c: get_standard_status(ctx, c) for c in engine.standards()}
    ns = status.get("NS") or status["S1"]
    off = [c for c, s in status.items() if reg.get(s["rag"]["fact"]).value != "Green"]
    L += ["## Headline", "",
          f"Jobs delivered as promised: {{{ns['value']['fact']}}} against a target of {{{ns['target']['fact']}}} "
          f"({{{ns['rag']['fact']}}}), over {{{ns['jobs_judged']['fact']}}} jobs judged in the last "
          f"{{{ns['window']['days']['fact']}}} days. "
          + (f"Standards not Green: {', '.join(off)}." if off else "Every standard is Green."), ""]

    # ------------------------------------------------------------------ data
    L += ["## Data", "", "### Service standards", ""]
    burn = reg.ref(config.standards()["burn_window_days"], "count", "burn-rate window, days", src_cfg)
    for c, s in status.items():
        L.append(f"- {c} {s['name']}: {{{s['value']['fact']}}} vs target {{{s['target']['fact']}}}, "
                 f"{{{s['rag']['fact']}}}, error budget left {{{s['error_budget_remaining']['fact']}}}, "
                 f"burn rate {{{s['burn_rate_7d']['fact']}}} over the last {{{burn['fact']}}} days. Owner: {s['owner']}.")
    fs = cli_tools.list_findings(ctx)["findings"]
    fs = [f for f in fs if f["detector"] == "slice_concentration"]
    fs.sort(key=lambda f: -reg.get(f["ratio"]["fact"]).value)
    L += ["", "### Where misses concentrate (Monitoring findings)", ""]
    if not fs:
        L.append("- No slice of jobs misses a standard more often than the rest, by the detector's rules "
                 f"(checked over {{{ns['jobs_judged']['fact']}}} judged jobs).")
    for f in fs[:MAX_FINDINGS]:
        L.append(f"- {f['standard']} in {f['slice']}: miss rate {{{f['miss_rate']['fact']}}} vs "
                 f"{{{f['comparison_miss_rate']['fact']}}} for other jobs ({{{f['ratio']['fact']}}}), "
                 f"over {{{f['jobs']['fact']}}} jobs. Finding {f['finding_id']}.")
    if len(fs) > MAX_FINDINGS:
        more = reg.ref(len(fs) - MAX_FINDINGS, "count", "further findings not listed", src)
        L.append(f"- {{{more['fact']}}} further findings are listed on the dashboard.")
    ar = cli_tools.list_at_risk(ctx)
    L += ["", "### Jobs at risk in the next days", "",
          f"- {{{ar['jobs_matching']['fact']}}} open jobs are flagged at risk"
          + (": " + ", ".join(f"{k} {{{v['fact']}}}" for k, v in ar["by_rule"].items()) if ar["by_rule"] else "")
          + ". R1 unclaimed near the window, R2 Pro overbooked, R3 unreliable Pro, R4 region short of slots, W1 severe weather (watch)."]

    # ------------------------------------------------------------------ actions
    L += ["", "### Actions this week", ""]
    if db is not None:
        week_ago = (now - timedelta(days=7)).strftime(TS)
        props = db.select("proposals", "created_sim >= ?", (week_ago,), limit=10000)
        by = Counter(p["status"] for p in props)
        ex = db.select("executions", "executed_sim >= ?", (week_ago,), limit=100000)
        done = [e for e in ex if e["status"] == "executed"]
        spend = sum(e["cost_usd"] or 0 for e in done)
        pols = db.select("policies", "status = 'active'", limit=1000)
        f_p = reg.ref(len(props), "count", "proposals made in the last 7 days", src)
        f_pend = reg.ref(by.get("pending", 0), "count", "of those, still pending approval", src)
        f_ap = reg.ref(by.get("approved", 0), "count", "of those, approved", src)
        f_rj = reg.ref(by.get("rejected", 0), "count", "of those, rejected", src)
        f_ex = reg.ref(len(done), "count", "simulated actions executed in the last 7 days", src)
        f_sp = reg.ref(spend, "usd", "incentive spend on executed actions, last 7 days", src)
        f_pol = reg.ref(len(pols), "count", "active policies", src)
        L += [f"- Proposals: {{{f_p['fact']}}} made; {{{f_ap['fact']}}} approved, {{{f_rj['fact']}}} rejected, "
              f"{{{f_pend['fact']}}} waiting on /queue.",
              f"- Executed against the simulated world: {{{f_ex['fact']}}} actions, spend {{{f_sp['fact']}}}; "
              f"active policies {{{f_pol['fact']}}}."]
    else:
        L.append("- Ops state not available to this run, so actions are not summarised (see /queue and /audit).")

    # ------------------------------------------------------------------ evidence
    xp = cli_tools.list_experiments(ctx, db)
    L += ["", "### What we know works (randomized experiments)", ""]
    if xp["read_out"]:
        for x in xp["read_out"]:
            L.append(f"- {x['experiment_id']} {x['action']}: lift {{{x['lift']['fact']}}} "
                     f"(CI {{{x['ci_low']['fact']}}} to {{{x['ci_high']['fact']}}}, p {{{x['p_value']['fact']}}}, "
                     f"units {{{x['n_treat']['fact']}}} vs {{{x['n_control']['fact']}}}); recommendation "
                     f"{x['recommendation']}, decision {x['decision'] or 'not yet recorded'}.")
    else:
        n_run = reg.ref(len(xp["still_running"]), "count", "experiments still running", src)
        L.append(f"- No experiment has read out yet ({{{n_run['fact']}}} running). Until one does, every "
                 "result from one-off actions or policies is observational.")
    rt = cli_tools.get_retention_summary(ctx)
    L += ["", "### What failures cost (observational)", ""]
    if rt.get("churn_multiplier_after_failure"):
        fu = reg.ref(retention.FOLLOW_UP_DAYS, "count", "retention follow-up, days", src_cfg)
        L.append(f"- Customers with a failed job kept booking at {{{rt['customer_retention_60d_after_failure']['fact']}}} "
                 f"over {{{fu['fact']}}} days vs {{{rt['customer_retention_60d_no_failure']['fact']}}} without one "
                 f"({{{rt['churn_multiplier_after_failure']['fact']}}} the churn). Observational, not causal.")
        L.append(f"- LTV at risk from {{{rt['customers_with_recent_failure']['fact']}}} customers with a recent failure: "
                 f"{{{rt['ltv_at_risk_usd']['fact']}}} (LTV {{{rt['ltv_usd']['fact']}}} per customer).")

    # ------------------------------------------------------------------ recommendation + plan
    L += ["", "## Recommendation", ""]
    top = fs[:3]
    if top:
        for f in top:
            dim = f["slice"].split("=", 1)[0]
            L.append(f"- {f['standard']} in {f['slice']} ({{{f['miss_rate']['fact']}}} misses vs "
                     f"{{{f['comparison_miss_rate']['fact']}}}): diagnose it with the Analysis agent, then "
                     f"{NEXT_STEP.get(dim, 'decide from the playbook')}. Owner: {stds[f['standard']]['owner']}.")
    if rt.get("ltv_at_risk_by_region"):
        g = rt["ltv_at_risk_by_region"][0]
        L.append(f"- Prioritise {g['region_id']}, which holds the most LTV at risk ({{{g['ltv_at_risk_usd']['fact']}}}): "
                 "contact customers whose jobs failed recently, from the playbook, after approval.")
    if not top and not rt.get("ltv_at_risk_by_region"):
        L.append(f"- Hold course; keep monitoring (north star {{{ns['value']['fact']}}}).")

    due1 = reg.ref((now + timedelta(days=1)).strftime("%Y-%m-%d"), "date", "due date: next day", src_clock)
    due3 = reg.ref((now + timedelta(days=3)).strftime("%Y-%m-%d"), "date", "due date: in three days", src_clock)
    due7 = reg.ref((now + timedelta(days=7)).strftime("%Y-%m-%d"), "date", "due date: next review", src_clock)
    L += ["", "## Plan to execute", "",
          f"- By {{{due1['fact']}}}: owners of each standard not Green review its findings and diagnoses (service-standard SOP).",
          f"- By {{{due1['fact']}}}: Service Delivery on-call clears the at-risk queue, {{{ar['jobs_matching']['fact']}}} jobs "
          "flagged, approving or rejecting each option on /queue.",
          f"- By {{{due3['fact']}}}: for the largest finding, approve an incentive policy or a randomized test, "
          "so the next review can say whether it works.",
          f"- By {{{due7['fact']}}}: next review; report what was approved, executed and learned."]
    text = "\n".join(L) + "\n"
    v = cli_tools.verify_text(text, ctx)
    if not v["ok"]:
        raise WbrError("WBR failed verification: " + "; ".join(v["errors"]))
    return {"as_of": now.strftime(TS), "markdown": text, "rendered": v["rendered"], "sources": v["sources"],
            "sources_markdown": cli_tools.sources_markdown(v["sources"]), "facts_cited": v["facts_cited"]}


def to_html(md: str) -> str:
    """Minimal markdown (headings, bullets, paragraphs, **bold**, `code`) to escaped HTML for /wbr."""
    import html
    import re

    def inline(t):
        t = html.escape(t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
        return re.sub(r"`(.+?)`", r"<code>\1</code>", t)
    out, in_list = [], False
    for line in md.splitlines():
        if line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(line[2:])}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if not line.strip():
            continue
        m = re.match(r"(#{1,4}) (.*)", line)
        out.append(f"<h{len(m.group(1)) + 1}>{inline(m.group(2))}</h{len(m.group(1)) + 1}>" if m else f"<p>{inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def main(argv: Optional[list] = None):
    import httpx
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", help="write the memo here (markdown)")
    a = ap.parse_args(argv)
    from ops.cli import base_url
    r = httpx.get(f"{base_url()}/api/wbr", timeout=120)
    r.raise_for_status()
    d = r.json()
    memo = d["rendered"].rstrip() + "\n" + d["sources_markdown"] + "\n"
    if a.out:
        from pathlib import Path
        Path(a.out).write_text(memo)
        print(f"wrote {a.out}")
    else:
        print(memo)


if __name__ == "__main__":
    main()
