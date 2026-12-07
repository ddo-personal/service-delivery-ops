"""EVALUATION SIDE ONLY. Run every scorer, then write the report.

  python -m eval.run_all                 dev seeds 1-20, offline agents (no cost)
  python -m eval.run_all --holdout       hold-out seeds 1001-1005, once (each scorer refuses a second run)

Live agent scoring is separate because it costs credits: python -m eval.score_agents --mode live ...
"""

import argparse
import subprocess
import sys

SCORERS = ["eval.verify_plants", "eval.score_detection", "eval.score_at_risk", "eval.score_experiments",
           "eval.score_retention", "eval.score_agents"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1-20")
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args()
    args = ["--holdout"] if a.holdout else ["--seeds", a.seeds]
    failed = []
    for m in SCORERS:
        if m == "eval.verify_plants":
            cmd = [sys.executable, "-m", m]          # checks the default dataset (data/), seed 1
        else:
            cmd = [sys.executable, "-m", m, *args] + (["--mode", "fake"] if m == "eval.score_agents" else [])
        print(f"\n=== {' '.join(cmd[1:])}", flush=True)
        if subprocess.run(cmd).returncode:
            failed.append(m)
    subprocess.run([sys.executable, "-m", "eval.report"] + (["--holdout"] if a.holdout else []))
    if failed:
        sys.exit(f"failed: {failed}")


if __name__ == "__main__":
    main()
