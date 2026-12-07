import httpx
import pytest

from ops.clients.base import ApiClient, ApiError


def make(responses):
    seq = iter(responses)

    def handler(request):
        status, headers = next(seq)
        return httpx.Response(status, json={"data": [], "has_more": False} if status == 200 else {"error": "x"},
                              headers=headers)
    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://svc")


def test_retries_transient_errors_and_honours_retry_after():
    slept = []
    api = ApiClient("svc", "http://svc", "t", http=make([(503, {}), (429, {"Retry-After": "1"}), (200, {})]),
                    sleep=slept.append)
    assert api.get("/v1/x")["data"] == []
    assert api.calls[-1].attempts == 3
    assert slept[1] == 1.0


def test_gives_up_after_retries():
    api = ApiClient("svc", "http://svc", "t", http=make([(503, {})] * 10), retries=2, sleep=lambda s: None)
    with pytest.raises(ApiError) as e:
        api.get("/v1/x")
    assert e.value.status == 503


def test_client_errors_are_not_retried():
    api = ApiClient("svc", "http://svc", "t", http=make([(404, {}), (200, {})]), sleep=lambda s: None)
    with pytest.raises(ApiError):
        api.get("/v1/x")
    assert api.calls[-1].attempts == 1


def test_sends_bearer_token():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["Authorization"]
        return httpx.Response(200, json={})
    api = ApiClient("svc", "http://svc", "tok", http=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://svc"))
    api.get("/v1/x")
    assert seen["auth"] == "Bearer tok"
