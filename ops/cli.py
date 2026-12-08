"""ops.cli: the Claude Code layer's command line (used by .claude/skills/service-delivery).

Talks to the running ops app (start everything with `.venv/bin/python -m launcher`), which runs
the tools on its replica of the simulators' APIs. Every number comes back as a fact
{"fact": "F12", "display": "..."}; an answer is drafted with {F#} placeholders and checked with
`verify`, which renders it with the values and lists the sources.

  .venv/bin/python -m ops.cli session new                 start a session (fresh fact registry)
  .venv/bin/python -m ops.cli tools list                  tools and their arguments
  .venv/bin/python -m ops.cli tools list_at_risk rule=R1  run a tool (args as key=value, or --json '{...}')
  .venv/bin/python -m ops.cli verify draft.md             verify + render a drafted answer (or - for stdin)
  .venv/bin/python -m ops.cli diagnose FND-... --file dx.json --model claude-opus-5-5
                                                          verify a structured diagnosis (max 2 retries,
                                                          then dropped) and record it for replay
  .venv/bin/python -m ops.cli propose C2 --who "Dana" --rationale-file why.md
                                                          queue a code-built option for human approval

Exit codes: 0 ok, 1 verifier rejected the draft or rationale, 2 usage or API error.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import List, Optional

import httpx

ROOT = Path(__file__).resolve().parents[1]
SESSION_FILE = ROOT / "ops_state" / "cli_session.json"


def base_url() -> str:
    if os.environ.get("OPS_URL"):
        return os.environ["OPS_URL"].rstrip("/")
    from ops import config
    return f"http://127.0.0.1:{config.ops_settings()['port']}"


def parse_value(v: str):
    try:
        return json.loads(v)
    except ValueError:
        return v


def parse_args_kv(pairs: List[str]) -> dict:
    out = {}
    for p in pairs:
        if "=" not in p:
            raise SystemExit(f"argument '{p}' must be key=value")
        k, v = p.split("=", 1)
        out[k] = parse_value(v)
    return out


class Cli:
    def __init__(self, client=None, session_file: Path = SESSION_FILE, out=None):
        self.client = client or httpx.Client(base_url=base_url(), timeout=120)
        self.session_file = session_file
        self.out = out or sys.stdout

    def say(self, s: str):
        print(s, file=self.out)

    def call(self, method: str, path: str, **kw):
        try:
            r = self.client.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise RuntimeError(f"cannot reach the ops app at {base_url()} ({type(e).__name__}). "
                               "Start it with: .venv/bin/python -m launcher") from e
        data = r.json()
        if r.status_code >= 400:
            raise RuntimeError(json.dumps(data, indent=1))
        return data

    # --------------------------------------------------------------- session
    def session_id(self) -> str:
        if not self.session_file.exists():
            return self.new_session()["session_id"]
        return json.loads(self.session_file.read_text())["session_id"]

    def new_session(self) -> dict:
        d = self.call("POST", "/api/cli/sessions")
        self.session_file.parent.mkdir(parents=True, exist_ok=True)
        self.session_file.write_text(json.dumps(d))
        return d

    def with_session(self, method: str, path: str, **kw):
        """Retry once with a new session if the app restarted and forgot ours."""
        sid = self.session_id()
        try:
            return self.call(method, path.format(sid=sid), **kw)
        except RuntimeError as e:
            if "no CLI session" not in str(e):
                raise
            sid = self.new_session()["session_id"]
            self.say(f"(the ops app restarted; started new session {sid}: earlier fact ids are gone)")
            return self.call(method, path.format(sid=sid), **kw)

    # --------------------------------------------------------------- commands
    def cmd_session(self, a) -> int:
        if a.action == "new":
            self.say(json.dumps(self.new_session(), indent=1))
        else:
            self.say(self.session_file.read_text() if self.session_file.exists() else "no session yet")
        return 0

    def cmd_tools(self, a) -> int:
        if a.name == "list":
            for t in self.call("GET", "/api/cli/tools")["tools"]:
                args = t.get("args") or {k: v.get("type", v) if isinstance(v, dict) else v
                                         for k, v in (t.get("input_schema") or {}).get("properties", {}).items()}
                self.say(f"{t['name']}  ({t['kind']})\n    {t['description']}\n    args: {json.dumps(args)}")
            return 0
        args = json.loads(a.json) if a.json else {}
        args.update(parse_args_kv(a.args))
        res = self.with_session("POST", f"/api/cli/sessions/{{sid}}/tools/{a.name}", json=args)
        self.say(json.dumps(res, indent=1, default=str))
        return 0

    def cmd_verify(self, a) -> int:
        text = sys.stdin.read() if a.file == "-" else Path(a.file).read_text()
        res = self.with_session("POST", "/api/cli/sessions/{sid}/verify", json={"text": text})
        if a.json:
            self.say(json.dumps(res, indent=1, default=str))
        elif res["ok"]:
            self.say(res["rendered"].rstrip() + "\n" + res["sources_markdown"])
        else:
            self.say("REJECTED by the verifier. Fix these and verify again (max 2 retries, then drop the answer):")
            for e in res["errors"]:
                self.say(f"- {e}")
        return 0 if res["ok"] else 1

    def cmd_diagnose(self, a) -> int:
        raw = sys.stdin.read() if a.file == "-" else Path(a.file).read_text()
        try:
            dx = json.loads(raw)
        except ValueError as e:
            self.say(f"error: {a.file} is not valid JSON ({e})")
            return 2
        try:
            res = self.with_session("POST", "/api/cli/sessions/{sid}/diagnosis",
                                    json={"finding_id": a.finding_id, "diagnosis": dx, "model": a.model,
                                          "record": not a.no_record})
        except RuntimeError as e:
            try:
                body = json.loads(str(e))
            except ValueError:
                raise e
            if body.get("status") not in ("rejected", "dropped"):
                raise RuntimeError(body.get("error") or str(e))
            if body["status"] == "dropped":
                self.say(f"DROPPED: {body.get('note') or body.get('error')}. Nothing was recorded."
                         + (" Last errors:" if body.get("errors") else ""))
            else:
                self.say(f"REJECTED by the verifier (draft {body['drafts']}; {body['retries_left']} "
                         "retr{} left). Fix exactly these and submit again:".format("y" if body["retries_left"] == 1 else "ies"))
            for err in body.get("errors", []):
                self.say(f"- {err}")
            return 1
        self.say(f"ACCEPTED by the verifier (draft {res['drafts']}).")
        if res.get("recording_file"):
            self.say(f"Recorded: {res['recording_file']} (replayed on {res['view']} in AGENT_MODE=replay)")
        self.say(f"View: {base_url()}{res['view']}")
        return 0

    def cmd_propose(self, a) -> int:
        rationale = Path(a.rationale_file).read_text() if a.rationale_file != "-" else sys.stdin.read()
        try:
            res = self.with_session("POST", "/api/cli/sessions/{sid}/propose",
                                    json={"candidate_id": a.candidate_id, "who": a.who, "rationale": rationale,
                                          "priority": a.priority})
        except RuntimeError as e:
            if "rejected by the verifier" not in str(e):
                raise
            self.say("REJECTED by the verifier; nothing was queued. Fix these and try again (max 2 retries):")
            for err in json.loads(str(e)).get("errors", []):
                self.say(f"- {err}")
            return 1
        self.say(json.dumps(res, indent=1))
        return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ops.cli", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("session", help="new | show")
    s.add_argument("action", choices=["new", "show"])
    t = sub.add_parser("tools", help="list, or run a tool")
    t.add_argument("name")
    t.add_argument("args", nargs="*", help="key=value")
    t.add_argument("--json", help="arguments as a JSON object")
    v = sub.add_parser("verify", help="verify and render a drafted answer")
    v.add_argument("file", help="path, or - for stdin")
    v.add_argument("--json", action="store_true")
    dg = sub.add_parser("diagnose", help="verify a structured diagnosis and record it for replay")
    dg.add_argument("finding_id")
    dg.add_argument("--file", required=True, help="diagnosis JSON (submit_diagnosis shape), or - for stdin")
    dg.add_argument("--model", required=True, help="the Claude model the investigation ran on")
    dg.add_argument("--no-record", action="store_true", help="verify and show in the app, but write no recording")
    pr = sub.add_parser("propose", help="queue a code-built candidate for human approval")
    pr.add_argument("candidate_id")
    pr.add_argument("--who", required=True, help="the person proposing")
    pr.add_argument("--rationale-file", required=True, help="drafted rationale with {F#} placeholders (- for stdin)")
    pr.add_argument("--priority", default="this_week", choices=["now", "this_week", "later"])
    return p


def main(argv: Optional[List[str]] = None, cli: Optional[Cli] = None) -> int:
    a = build_parser().parse_args(argv)
    cli = cli or Cli()
    try:
        return getattr(cli, f"cmd_{a.cmd}")(a)
    except RuntimeError as e:
        cli.say(f"error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
