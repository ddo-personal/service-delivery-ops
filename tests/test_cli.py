"""Claude Code layer: ops.cli against the ops app (in-process), cli_tools.items / verify_text."""

import io
import json

import pytest
from fastapi.testclient import TestClient

from ops import cli_tools
from ops.cli import Cli, main


# ------------------------------------------------------------------ markdown claims
def test_items_split_bullets_paragraphs_headings():
    text = ("# Title {F1}\n\nFirst paragraph line one\nline two.\n\n- bullet a\n  continues\n"
            "* bullet b\n1. numbered\n\nclosing para")
    its = cli_tools.items(text)
    assert [i["kind"] for i in its] == ["heading", "paragraph", "bullet", "bullet", "bullet", "paragraph"]
    assert its[1]["text"] == "First paragraph line one line two."
    assert its[2]["text"] == "bullet a continues"


# ------------------------------------------------------------------ CLI over the ops app
@pytest.fixture
def ops_cli(all_http, fresh_world, tmp_path):
    from ops.web.app import create_app
    with TestClient(create_app(http=all_http, background=False)) as c:
        out = io.StringIO()
        yield Cli(client=c, session_file=tmp_path / "cli_session.json", out=out), out


def run(cli_out, *argv):
    cli, out = cli_out
    out.seek(0)
    out.truncate()
    code = main(list(argv), cli=cli)
    return code, out.getvalue()


def tool(cli_out, *argv):
    code, text = run(cli_out, "tools", *argv)
    assert code == 0, text
    return json.loads(text)


def incentive_job(cli_out):
    """An at-risk job that has at least two incentive options (amounts differ)."""
    res = tool(cli_out, "list_at_risk", "rule=R1")["result"]
    for jid in sorted({r["job_id"] for r in res["jobs"]}):
        cands = tool(cli_out, "get_candidates", f"job_id={jid}")["result"]["candidates"]
        inc = [c for c in cands if c["action"] == "offer_incentive"]
        if len(inc) >= 2:
            return jid, inc
    pytest.skip("no at-risk job with two incentive options at this clock")


def test_session_and_tool_list(ops_cli):
    code, text = run(ops_cli, "session", "new")
    assert code == 0 and json.loads(text)["session_id"].startswith("CLI-")
    code, text = run(ops_cli, "tools", "list")
    for name in ("compare_slices", "get_trend", "list_at_risk", "get_candidates", "list_experiments"):
        assert name in text


def test_tools_return_facts_not_raw_numbers(ops_cli):
    run(ops_cli, "session", "new")
    res = tool(ops_cli, "get_retention_summary")
    blob = json.dumps(res)
    assert '"fact": "F' in blob
    res = tool(ops_cli, "list_findings")
    assert "result" in res


def test_verify_accepts_cited_and_rejects_bad(ops_cli, tmp_path):
    run(ops_cli, "session", "new")
    jid, inc = incentive_job(ops_cli)
    f = inc[0]["facts"]
    good = tmp_path / "good.md"
    good.write_text(f"## {jid}\n\n- {jid} is still unclaimed {{{f['hours_to_window']['fact']}}} before its window.\n"
                    f"- An incentive of {{{f['amount']['fact']}}} would raise its payout to "
                    f"{{{f['new_payout']['fact']}}}.\n")
    code, text = run(ops_cli, "verify", str(good))
    assert code == 0, text
    assert f["amount"]["display"] in text and "**Sources**" in text

    bad = tmp_path / "bad.md"
    bad.write_text(f"- {jid} is unclaimed 49 hours out.\n\nThis paragraph cites nothing.\n"
                   f"- We sent the incentive {{{f['amount']['fact']}}}.\n- See {{F99999}}.\n")
    code, text = run(ops_cli, "verify", str(bad))
    assert code == 1
    assert "REJECTED" in text and text.count("\n- ") >= 4


def test_propose_checks_rationale_against_its_option(ops_cli, tmp_path):
    run(ops_cli, "session", "new")
    jid, inc = incentive_job(ops_cli)
    a, b = inc[0], inc[1]
    fa, fb = a["facts"], b["facts"]
    why = tmp_path / "why.md"

    # cites another option's amount: rejected, nothing queued
    why.write_text(f"{jid} is unclaimed {{{fa['hours_to_window']['fact']}}} before its window; an incentive of "
                   f"{{{fb['amount']['fact']}}} raises its payout to {{{fa['new_payout']['fact']}}}.")
    code, text = run(ops_cli, "propose", a["candidate_id"], "--who", "Test Lead", "--rationale-file", str(why))
    assert code == 1 and "REJECTED" in text

    # does not cite its own amount: rejected
    why.write_text(f"{jid} is unclaimed {{{fa['hours_to_window']['fact']}}} before its window.")
    code, text = run(ops_cli, "propose", a["candidate_id"], "--who", "Test Lead", "--rationale-file", str(why))
    assert code == 1 and "amount" in text

    # untraced number: rejected
    why.write_text(f"{jid} needs $5 more, see {{{fa['amount']['fact']}}}.")
    code, _ = run(ops_cli, "propose", a["candidate_id"], "--who", "Test Lead", "--rationale-file", str(why))
    assert code == 1

    # correct: queued as pending, attributed to the person, never executed
    why.write_text(f"{jid} is unclaimed {{{fa['hours_to_window']['fact']}}} before its window; an incentive of "
                   f"{{{fa['amount']['fact']}}} would raise its payout to {{{fa['new_payout']['fact']}}}.")
    code, text = run(ops_cli, "propose", a["candidate_id"], "--who", "Test Lead", "--rationale-file", str(why))
    assert code == 0, text
    res = json.loads(text)
    assert res["status"] == "pending" and res["proposal_id"].startswith("PRP-")
    cli, _ = ops_cli
    page = cli.client.get("/queue").text
    assert res["proposal_id"] in page and "claude_code (Test Lead)" in page


def test_propose_needs_a_person_and_a_known_option(ops_cli, tmp_path):
    run(ops_cli, "session", "new")
    why = tmp_path / "why.md"
    why.write_text("text")
    code, text = run(ops_cli, "propose", "C1", "--who", " ", "--rationale-file", str(why))
    assert code == 2 and "who" in text
    code, text = run(ops_cli, "propose", "C77", "--who", "Test Lead", "--rationale-file", str(why))
    assert code == 2 and "unknown candidate_id" in text


def test_lost_session_is_replaced(ops_cli):
    cli, _ = ops_cli
    cli.session_file.write_text(json.dumps({"session_id": "CLI-gone"}))
    code, text = run(ops_cli, "tools", "get_service_economics")
    assert code == 0 and "started new session" in text
    assert json.loads(cli.session_file.read_text())["session_id"] != "CLI-gone"
