"""1.5-12 adapters against trimmed real payloads (fixtures recorded 2026-12-24)."""

from pathlib import Path

import httpx
import pytest

from kestrel.enrich import enrich
from kestrel.http import RetryingClient
from kestrel.models import ApplyMethod
from kestrel.sources.personio import PersonioSource
from kestrel.sources.recruitee import RecruiteeSource
from kestrel.sources.smartrecruiters import SmartRecruitersSource
from kestrel.sources.workable import WorkableSource

FIX = Path(__file__).parent / "fixtures"


def test_smartrecruiters_list_and_detail(fixture):
    src = SmartRecruitersSource()
    jobs = src.parse("BoschGroup", fixture("smartrecruiters_boschgroup.json"))
    assert len(jobs) == 5
    j = jobs[0]
    assert j.company == "Bosch Group" and j.description == "" and j.posted_at is not None
    assert j.apply_method == ApplyMethod.SMARTRECRUITERS_FORM
    assert enrich(j).location.countries == ["CN"]

    full = src.parse_detail("BoschGroup", fixture("smartrecruiters_boschgroup_detail.json"))
    assert full.id == j.id and len(full.description) > 500
    assert full.url.startswith("https://jobs.smartrecruiters.com/BoschGroup/")


def test_smartrecruiters_paginates_and_hydrates(fixture):
    page = fixture("smartrecruiters_boschgroup.json")
    detail = fixture("smartrecruiters_boschgroup_detail.json")
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.path.endswith("/postings"):
            offset = int(request.url.params["offset"]) if "offset" in request.url.params else 0
            content = page["content"] if offset < 200 else []
            return httpx.Response(200, json={"totalFound": 250, "content": content})
        return httpx.Response(200, json=detail)

    client = RetryingClient(httpx.Client(transport=httpx.MockTransport(handler)))
    src = SmartRecruitersSource()
    got = src.fetch_board(client, "BoschGroup")
    jobs = got.jobs
    assert got.complete and len(jobs) == 10
    assert sum("offset=" in u for u in seen) == 3  # pages at 0 and 100, empty at 200
    hydrated = src.hydrate(client, jobs[0])
    assert hydrated.description


def test_recruitee(fixture):
    jobs = RecruiteeSource().parse("channable", fixture("recruitee_channable.json"))
    assert len(jobs) == 5
    j = jobs[0]
    assert j.company == "Channable" and j.workplace_type == "hybrid"
    assert j.apply_url.endswith("/c/new") and len(j.description) > 500
    e = enrich(j)
    assert (e.comp.source, e.comp.currency, e.comp.annual_min, e.comp.annual_max) == ("structured", "EUR", 100000,
                                                                                      120000)
    assert e.location.countries == ["NL"] and e.location.hybrid


def test_workable(fixture):
    jobs = WorkableSource().parse("huggingface", fixture("workable_huggingface.json"))
    assert len(jobs) == 5
    j = jobs[0]
    assert j.company == "Hugging Face" and j.external_id == "81B46579FE"
    assert j.remote and j.apply_url == "https://apply.workable.com/j/81B46579FE/apply"
    assert len(j.description) > 500
    assert "FR" in enrich(j).location.countries


def test_personio_xml():
    src = PersonioSource()
    import xml.etree.ElementTree as ET

    jobs = src.parse("personio", ET.fromstring((FIX / "personio_personio.xml").read_bytes()))
    assert len(jobs) == 5
    j = jobs[0]
    assert j.company.startswith("Personio") and j.location == "Munich"
    assert "The Role" in j.description and len(j.description) > 1000
    assert j.apply_url.startswith("https://personio.jobs.personio.de/job/")
    assert enrich(j).location.countries == ["DE"]


@pytest.mark.parametrize(("source", "status"), [
    (RecruiteeSource(), 404), (WorkableSource(), 404), (PersonioSource(), 404),
])
def test_unknown_boards_raise_not_found(source, status):
    from kestrel.sources.base import BoardNotFound

    client = RetryingClient(httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status))))
    with pytest.raises(BoardNotFound):
        source.fetch_board(client, "nope")


def test_smartrecruiters_empty_counts_as_missing_for_resolver():
    from kestrel.resolver import _probe

    client = RetryingClient(httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"totalFound": 0, "content": []}))))
    assert _probe(client, SmartRecruitersSource(), "nope") is None


def test_list_refresh_keeps_hydrated_description(tmp_path, fixture):
    """Regression: each discover re-listed SmartRecruiters jobs without descriptions, wiping the
    hydrated text and logging a bogus JD change."""
    from kestrel.store import Store

    src = SmartRecruitersSource()
    store = Store(tmp_path / "t.db")
    listed = src.parse("BoschGroup", fixture("smartrecruiters_boschgroup.json"))[0]
    store.upsert([listed])
    full = src.parse_detail("BoschGroup", fixture("smartrecruiters_boschgroup_detail.json"))
    store.upsert([full])
    store.upsert([listed])  # next discover
    row = store.get(full.id)
    assert row["description"] == full.description
    assert store.versions(full.id) == [] and not store.events(full.id, kind="jd_changed")


def test_smartrecruiters_location_drops_empty_parts(fixture):
    payload = fixture("smartrecruiters_boschgroup.json")
    payload["content"][0]["location"]["fullLocation"] = "Lisboa, , Portugal"
    job = SmartRecruitersSource().parse("BoschGroup", payload)[0]
    assert job.location == "Lisboa, Portugal"
