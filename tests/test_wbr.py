"""Phase 8: Weekly Business Review (code-written, verified, cited). No model calls."""

import re

from fastapi.testclient import TestClient

from ops import wbr


def test_wbr_api_and_page(all_http):
    from ops.web.app import create_app
    with TestClient(create_app(http=all_http, background=False)) as c:
        d = c.get("/api/wbr").json()
        assert d["facts_cited"] > 10
        for section in ("## Headline", "## Data", "## Recommendation", "## Plan to execute"):
            assert section in d["markdown"]
        assert "{F" not in d["rendered"]                       # every placeholder rendered
        body = re.sub(r"\{F\d+\}", "", d["markdown"])
        # template text carries no raw figures of its own (ids and section codes aside)
        stray = [m for m in re.findall(r"(?<![A-Za-z0-9_-])\d[\d,.]*%?", body)]
        assert stray == [], stray
        assert len(d["sources"]) == d["facts_cited"]
        page = c.get("/wbr")
        assert page.status_code == 200 and "Weekly Business Review" in page.text and "Sources" in page.text


def test_to_html_escapes_and_structures():
    h = wbr.to_html("# T\n\n- a <b>x</b> **bold** `code`\n- b\n\npara & more")
    assert "<h2>T</h2>" in h and "<ul>" in h and h.count("<li>") == 2
    assert "&lt;b&gt;" in h and "<strong>bold</strong>" in h and "<code>code</code>" in h
    assert "<p>para &amp; more</p>" in h
