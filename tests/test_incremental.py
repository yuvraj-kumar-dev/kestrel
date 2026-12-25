"""Incremental discovery (docs/STAGE1_REVIEW.md §7a, PF1-PF5): conditional fetch, change keys,
light rows, hydration, and the fast path making the same decisions as the full path."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from kestrel import pipeline
from kestrel import store as store_mod
from kestrel.config import init_workspace, load_workspace
from kestrel.http import RetryingClient
from kestrel.models import Preferences, Stage
from kestrel.sources import BoardFetch, BoardResult
from kestrel.sources.greenhouse import GreenhouseSource
from kestrel.store import Store

RECENT = (datetime.now(UTC) - timedelta(days=3)).isoformat()


def gh_job(i: int, title: str, location: str = "New York, NY", updated: str = "2026-12-01T00:00:00Z") -> dict:
    return {"id": i, "title": title, "location": {"name": location}, "updated_at": updated,
            "first_published": RECENT, "absolute_url": f"https://acme.example/jobs/{i}", "company_name": "Acme",
            "departments": [], "offices": [], "content": f"&lt;p&gt;Job {i}: Python and SQL.&lt;/p&gt;"}


class FakeGreenhouse:
    """A Greenhouse board API: light list (ETag + 304), full list, and per-job detail."""

    def __init__(self, jobs: list[dict]):
        self.jobs = jobs
        self.etag = '"v1"'
        self.fail_detail = False
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, query = request.url.path, request.url.query.decode()
        if path.endswith("/jobs") and "content=true" in query:
            self.calls.append("full")
            return httpx.Response(200, json={"jobs": self.jobs})
        if path.endswith("/jobs"):
            if request.headers.get("If-None-Match") == self.etag:
                self.calls.append("304")
                return httpx.Response(304)
            self.calls.append("light")
            light = [{k: v for k, v in j.items() if k not in ("content", "offices", "departments")}
                     for j in self.jobs]
            return httpx.Response(200, json={"jobs": light}, headers={"ETag": self.etag})
        job_id = int(path.rsplit("/", 1)[1])
        self.calls.append(f"detail:{job_id}")
        if self.fail_detail:
            return httpx.Response(500)
        return httpx.Response(200, json=next(j for j in self.jobs if j["id"] == job_id))

    def change(self):
        self.etag = f'"v{int(self.etag.strip(chr(34))[1:]) + 1}"'


def _word(i: int) -> str:  # distinct titles, so dedupe does not fold them together
    return "".join(chr(97 + int(d)) for d in str(i)) + "team"


def board(n: int = 50, matching: int = 3) -> list[dict]:
    return [gh_job(i, f"Data Engineer, {_word(i)}" if i < matching else f"Account Executive, {_word(i)}")
            for i in range(n)]


@pytest.fixture
def env(tmp_path, monkeypatch):
    init_workspace(tmp_path)
    ws = load_workspace(tmp_path)
    prefs = Preferences(title_include=["data engineer"], locations=["New York"])
    object.__setattr__(ws, "preferences", lambda: prefs)
    store = Store(ws.db_path)
    yield ws, store
    store.close()


def client_for(api) -> RetryingClient:
    return RetryingClient(httpx.Client(transport=httpx.MockTransport(api)), sleep=lambda s: None)


def run(ws, store, api, keep=True):
    client = client_for(api)
    res = pipeline.discover(ws, store, ["greenhouse:acme"], keep=pipeline.cheap_keep(ws, store) if keep else None,
                            client=client)
    pipeline.run_filters(ws, store)
    hydrated = pipeline.hydrate_shortlisted(ws, store, client=client)
    return res, hydrated


# ---- PF1: conditional fetch ----------------------------------------------------------------

def test_304_closes_nothing_and_writes_no_jobs(env):
    ws, store = env
    api = FakeGreenhouse(board())
    run(ws, store, api)
    before = store.db.execute("SELECT id, last_seen, is_open FROM jobs ORDER BY id").fetchall()
    res, _ = run(ws, store, api)
    assert api.calls[-1] == "304" and res.not_modified == {"greenhouse:acme"} and res.closed == 0
    after = store.db.execute("SELECT id, last_seen, is_open FROM jobs ORDER BY id").fetchall()
    assert [tuple(r) for r in after] == [tuple(r) for r in before]
    health = store.board_health()[0]
    assert health["status"] == "ok" and health["job_count"] == 50  # a 304 never makes a board "empty"


def test_200_after_304_is_processed_and_etag_replaced(env):
    ws, store = env
    api = FakeGreenhouse(board())
    run(ws, store, api)
    run(ws, store, api)  # 304
    api.jobs = api.jobs[:-1]  # one job closes
    api.change()
    res, _ = run(ws, store, api)
    assert res.closed == 1 and not res.not_modified
    assert store.validators()["greenhouse:acme"]["etag"] == api.etag


def test_fetch_board_sends_validators():
    api = FakeGreenhouse(board(3))
    src = GreenhouseSource()
    got = src.fetch_board(client_for(api), "acme", lazy=True)
    assert got.etag == '"v1"' and not got.not_modified
    again = src.fetch_board(client_for(api), "acme", validators={"etag": got.etag}, lazy=True)
    assert again.not_modified and again.jobs == []


# ---- PF2: per-job change keys --------------------------------------------------------------

def _parsed(jobs: list[dict]):
    return GreenhouseSource().parse("acme", {"jobs": jobs}, lazy=True)


def test_identical_board_is_not_reprocessed(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.db")
    store.upsert(_parsed(board(10)))
    calls = []
    real = store_mod.enrich
    monkeypatch.setattr(store_mod, "enrich", lambda job: calls.append(job.id) or real(job))
    jobs = _parsed(board(10))
    counts = store.upsert(jobs)
    assert counts["unchanged"] == 10 and counts["updated"] == 0
    assert calls == [] and all(j.pending for j in jobs)  # nothing enriched, nothing sanitized
    store.close()


def test_changed_job_reprocessed_alone_with_version_row(tmp_path):
    store = Store(tmp_path / "t.db")
    store.upsert(_parsed(board(10)))
    changed = board(10)
    changed[4] = {**changed[4], "updated_at": "2026-12-20T00:00:00Z", "content": "&lt;p&gt;Rewritten.&lt;/p&gt;"}
    counts = store.upsert(_parsed(changed))
    assert counts["updated"] == 1 and counts["unchanged"] == 9
    assert store.db.execute("SELECT count(*) FROM job_versions").fetchone()[0] == 1
    store.close()


def test_enrich_version_bump_reprocesses_everything(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.db")
    store.upsert(_parsed(board(10)))
    monkeypatch.setattr(store_mod, "ENRICH_VERSION", store_mod.ENRICH_VERSION + 1)
    counts = store.upsert(_parsed(board(10)))
    assert counts["updated"] == 10 and counts["unchanged"] == 0
    store.close()


# ---- PF3 / PF4: light rows and hydration ---------------------------------------------------

def test_only_matching_jobs_are_hydrated(env):
    ws, store = env
    api = FakeGreenhouse(board(50, matching=3))
    _, hydrated = run(ws, store, api)
    assert api.calls.count("full") == 0
    assert sorted(c for c in api.calls if c.startswith("detail")) == ["detail:0", "detail:1", "detail:2"]
    assert hydrated == 3
    rows = {r["external_id"]: r for r in store.db.execute("SELECT * FROM jobs")}
    assert all(rows[str(i)]["hydrated"] and "Python" in rows[str(i)]["description"] for i in range(3))
    light = [r for r in rows.values() if not r["hydrated"]]
    assert len(light) == 47 and all(r["description"] == "" for r in light)


def test_hydration_failure_keeps_light_row(env):
    ws, store = env
    api = FakeGreenhouse(board(5, matching=1))
    api.fail_detail = True
    _, hydrated = run(ws, store, api)
    row = store.db.execute("SELECT * FROM jobs WHERE external_id = '0'").fetchone()
    assert hydrated == 0 and row["stage"] == Stage.SHORTLISTED.value and row["hydrated"] == 0
    api.fail_detail = False
    _, hydrated = run(ws, store, api)  # retried on the next run
    assert hydrated == 1


def test_loosened_filter_hydrates_newly_matching(env):
    ws, store = env
    api = FakeGreenhouse(board(6, matching=1))
    run(ws, store, api)
    prefs = Preferences(title_include=["data engineer", "account executive"], locations=["New York"])
    object.__setattr__(ws, "preferences", lambda: prefs)
    pipeline.run_filters(ws, store, refilter=True)  # what `kestrel filter --all` does
    assert pipeline.hydrate_shortlisted(ws, store, client=client_for(api)) == 5
    assert store.db.execute("SELECT count(*) FROM jobs WHERE hydrated = 0").fetchone()[0] == 0


def test_closure_from_light_list(env):
    ws, store = env
    api = FakeGreenhouse(board(5, matching=1))
    run(ws, store, api)
    api.jobs = api.jobs[1:]  # the matching (hydrated) job closes
    api.change()
    res, _ = run(ws, store, api)
    assert res.closed == 1 and store.db.execute("SELECT is_open FROM jobs WHERE external_id = '0'").fetchone()[0] == 0


def test_light_row_keeps_only_enrichment_raw(tmp_path):
    from kestrel.enrich import RAW_KEYS
    from kestrel.store import unpack_raw

    store = Store(tmp_path / "t.db")
    store.upsert(_parsed(board(3, matching=0)), keep=lambda job: False)
    raws = [unpack_raw(r[0]) for r in store.db.execute("SELECT raw FROM jobs")]
    assert all(set(r) <= set(RAW_KEYS.get("greenhouse", ())) for r in raws)
    assert store.reenrich(force=True) == 3  # still re-enrichable
    store.close()


def test_mode_only_locations_fall_back_to_full_list(env):
    ws, store = env
    jobs = board(4, matching=1)
    jobs[2] = gh_job(2, "Account Executive", location="Remote")
    api = FakeGreenhouse(jobs)
    run(ws, store, api)
    assert api.calls[:2] == ["light", "full"]


# ---- equivalence: fast path vs full path ---------------------------------------------------

def test_fast_path_matches_full_path(tmp_path):
    jobs = board(30, matching=4) + [gh_job(100, "Data Engineer", location="London, UK"),
                                    gh_job(101, "Senior Data Engineer", location="Remote")]
    results = {}
    for mode in ("fast", "full"):
        root = tmp_path / mode
        root.mkdir()
        init_workspace(root)
        ws = load_workspace(root)
        prefs = Preferences(title_include=["data engineer"], locations=["New York"], remote_regions=["US"])
        object.__setattr__(ws, "preferences", lambda prefs=prefs: prefs)
        store = Store(ws.db_path)
        run(ws, store, FakeGreenhouse(jobs), keep=mode == "fast")
        results[mode] = {r["id"]: (r["stage"], r["duplicate_of"], r["filter_reasons"])
                         for r in store.db.execute("SELECT * FROM jobs")}
        store.close()
    fast, full = results["fast"], results["full"]
    assert fast.keys() == full.keys()
    import json
    for job_id in fast:
        assert fast[job_id][:2] == full[job_id][:2], job_id
        assert set(json.loads(fast[job_id][2])) <= set(json.loads(full[job_id][2])), job_id


def test_discover_skips_signals_when_nothing_changed(env, monkeypatch):
    ws, store = env
    api = FakeGreenhouse(board(5))
    run(ws, store, api)
    calls = []
    monkeypatch.setattr(store, "update_signals", lambda *a, **k: calls.append(1))
    run(ws, store, api)  # 304, signals already computed today
    assert calls == []
    monkeypatch.setattr(pipeline, "iter_watchlist", lambda refs, client, **kw: iter(
        [BoardResult("greenhouse:acme", BoardFetch(_parsed(board(6))))]))
    pipeline.discover(ws, store, ["greenhouse:acme"])  # a new job: recompute
    assert calls == [1]


def test_compact_enrichment_round_trips(tmp_path):
    from kestrel.enrich import Enrichment, dump_enrichment, enrich

    for j in _parsed(board(3)) + _parsed([gh_job(9, "Data Engineer", location="Remote - US")]):
        j.materialize()
        e = enrich(j)
        text = dump_enrichment(e)
        assert Enrichment.model_validate_json(text) == e and '"version"' in text
        assert len(text) < len(e.model_dump_json())


def test_compact_slims_existing_rows(tmp_path):
    from kestrel.store import unpack_raw

    store = Store(tmp_path / "t.db")
    jobs = _parsed(board(3, matching=0))
    store.upsert(jobs)  # full rows, as stored before v11
    from kestrel.enrich import enrich

    store.db.execute("UPDATE jobs SET enrich_json = ?", (enrich(jobs[0]).model_dump_json(),))
    store.db.commit()
    out = store.compact([j.id for j in jobs])
    assert out["light"] == 3
    for r in store.db.execute("SELECT description, raw, enrich_json, hydrated FROM jobs"):
        assert r["description"] == "" and r["hydrated"] == 0 and unpack_raw(r["raw"]) == {}
        assert not r["enrich_json"].startswith('{"version"')
    store.close()
