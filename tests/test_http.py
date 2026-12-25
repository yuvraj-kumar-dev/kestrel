import threading
import time

import httpx
import pytest

from kestrel.http import RetryingClient
from kestrel.sources import fetch_watchlist
from kestrel.store import Store
from tests.test_sources import GH


def client_for(responses, sleeps=None):
    """MockTransport that replays `responses` (status codes, Responses or exceptions) in order."""
    calls = []

    def handler(request):
        calls.append(request.url.host)
        item = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, httpx.Response) else httpx.Response(item, json=GH)

    rc = RetryingClient(httpx.Client(transport=httpx.MockTransport(handler)),
                        sleep=(sleeps.append if sleeps is not None else lambda s: None))
    return rc, calls


def test_retries_5xx_then_succeeds():
    sleeps = []
    rc, calls = client_for([503, 502, 200], sleeps)
    assert rc.get("https://boards-api.greenhouse.io/x").status_code == 200
    assert len(calls) == 3 and len(sleeps) == 2
    assert sleeps[1] > sleeps[0]  # exponential backoff


def test_honors_retry_after_seconds():
    sleeps = []
    rc, _ = client_for([httpx.Response(429, headers={"Retry-After": "7"}), 200], sleeps)
    rc.get("https://api.lever.co/x")
    assert sleeps == [7.0]


def test_retry_after_is_capped():
    sleeps = []
    rc, _ = client_for([httpx.Response(429, headers={"Retry-After": "3600"}), 200], sleeps)
    rc.get("https://api.lever.co/x")
    assert sleeps == [30.0]


def test_gives_up_after_three_attempts():
    rc, calls = client_for([500])
    assert rc.get("https://x.test/").status_code == 500
    assert len(calls) == 3


def test_timeouts_retry_then_raise():
    rc, calls = client_for([httpx.ReadTimeout("slow")])
    with pytest.raises(httpx.ReadTimeout):
        rc.get("https://x.test/")
    assert len(calls) == 3


def test_404_is_not_retried():
    rc, calls = client_for([404])
    assert rc.get("https://x.test/").status_code == 404
    assert len(calls) == 1


def test_per_host_concurrency_limit():
    active, peak, lock = 0, 0, threading.Lock()

    def handler(request):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return httpx.Response(200, json=GH)

    rc = RetryingClient(httpx.Client(transport=httpx.MockTransport(handler)), per_host=4)
    fetch_watchlist([f"greenhouse:b{i}" for i in range(12)], client=rc, workers=12)
    assert peak <= 4


def test_board_health_tracking(tmp_path):
    store = Store(tmp_path / "t.db")
    store.record_board("lever", "acme", job_count=5)
    assert store.board_health()[0]["status"] == "ok"
    store.record_board("lever", "acme", error="HTTPStatusError: 503")
    assert store.board_health()[0]["status"] == "erroring"
    store.record_board("lever", "acme", error="HTTPStatusError: 503")
    store.record_board("lever", "acme", error="HTTPStatusError: 503")
    h = store.board_health()[0]
    assert h["status"] == "failing" and h["consecutive_failures"] == 3
    store.record_board("lever", "acme", job_count=0)
    h = store.board_health()[0]
    assert h["status"] == "emptied" and h["prev_job_count"] == 5
    store.record_board("lever", "acme", job_count=0)
    assert store.board_health()[0]["status"] == "emptied"  # stays flagged until jobs come back
    store.record_board("lever", "acme", job_count=2)
    assert store.board_health()[0]["status"] == "ok"


def test_discover_records_health(tmp_path, monkeypatch):
    from kestrel import pipeline
    from kestrel.config import init_workspace, load_workspace

    init_workspace(tmp_path)
    ws = load_workspace(tmp_path)

    def fake_iter(refs, client, **kw):
        from kestrel.sources import BoardFetch, BoardResult
        yield BoardResult("greenhouse:ok", BoardFetch([]))
        yield BoardResult("lever:gone", error="board not found")

    monkeypatch.setattr(pipeline, "iter_watchlist", fake_iter)
    store = Store(ws.db_path)
    pipeline.discover(ws, store, ["greenhouse:ok", "lever:gone"])
    status = {h["slug"]: h["status"] for h in store.board_health()}
    # 0 jobs on the first fetch is not "ok": the slug may be wrong (STAGE1_REVIEW B6)
    assert status == {"ok": "empty", "gone": "erroring"}
