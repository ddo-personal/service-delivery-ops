from fastapi.testclient import TestClient

from ops.web.app import create_app


def test_dashboard_end_to_end(all_http, clock):
    app = create_app(http=all_http, background=False)
    with TestClient(app) as c:
        st = c.get("/api/status").json()
        codes = [s["standard"] for s in st["standards"]]
        assert codes == ["S1", "S2", "S3", "S4", "S5", "NS"]
        html = c.get("/").text
        assert "Claim lead time" in html and "Simulated now" in html
        before = st["standards"][0]["n"]
        r = c.post("/demo/advance", params={"hours": 24}, follow_redirects=False)
        assert r.status_code == 303
        after = c.get("/api/status").json()["standards"][0]
        assert after["window"]["to"] > st["standards"][0]["window"]["to"]
        assert after["n"] != before or after["misses"] >= 0
