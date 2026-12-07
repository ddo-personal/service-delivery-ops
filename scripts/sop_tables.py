"""Fill the generated baseline table in docs/sop_service_standard.md from the ops app's API.

Baseline = the first four weeks of history (job-weighted); current = the 28-day rolling value.
Numbers come from GET /api/status (computed by ops code); this script only formats them.

  .venv/bin/python -m scripts.sop_tables        (needs the ops app running: python -m launcher)
"""

import os
import re
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
SOP = ROOT / "docs" / "sop_service_standard.md"
BASELINE_WEEKS = 4


def pct(x):
    return f"{100 * x:.1f}%"


def table(status: dict) -> str:
    rows = ["| Code | Target | Baseline (first 4 weeks) | Current (28 days) | RAG | Error budget left |",
            "|---|---|---|---|---|---|"]
    for s in status["standards"]:
        wk = [w for w in s["weekly"][:BASELINE_WEEKS] if w["n"] and w["value"] is not None]
        n = sum(w["n"] for w in wk)
        base = sum(w["value"] * w["n"] for w in wk) / n if n else None
        sign = "≥" if s["direction"] == "min" else "≤"
        rows.append(f"| {s['standard']} | {sign} {pct(s['target'])} | {pct(base) if base is not None else 'n/a'} | "
                    f"{pct(s['value'])} | {s['rag']} | {pct(max(0.0, s['budget_remaining']))} |")
    return (f"As of {status['as_of']} (simulated clock, seed 1). Weekly baseline window: "
            f"{status['standards'][0]['weekly'][0]['week_ending']} to "
            f"{status['standards'][0]['weekly'][BASELINE_WEEKS - 1]['week_ending']} (week ending).\n\n" + "\n".join(rows))


def main():
    url = os.environ.get("OPS_URL", "http://127.0.0.1:8000").rstrip("/")
    status = httpx.get(f"{url}/api/status", timeout=60).json()
    text = SOP.read_text()
    new = re.sub(r"(<!-- generated:baselines:start -->\n).*?(\n<!-- generated:baselines:end -->)",
                 lambda m: m.group(1) + table(status) + m.group(2), text, flags=re.S)
    SOP.write_text(new)
    print(table(status))


if __name__ == "__main__":
    main()
