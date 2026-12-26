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


# ---- Keka (fixture: trimmed real payload from niyo.keka.com, recorded 2026-12-26) -------------

def test_keka_parse(fixture):
    from kestrel.sources.keka import KekaSource

    jobs = KekaSource().parse("niyo", fixture("keka_niyo.json"), company="Niyo")
    by = {j.title: j for j in jobs}
    apm = by["Associate Product Manager"]
    assert apm.company == "Niyo" and apm.location == "Bengaluru, India" and apm.apply_method == ApplyMethod.KEKA_FORM
    assert apm.url == f"https://niyo.keka.com/careers/jobdetails/{apm.external_id}" and apm.posted_at is not None
    assert apm.description.startswith("Requires 1-2 years of experience.")
    assert enrich(apm).seniority.years_min == 1
    intern = by["Product Builder Intern"]
    assert intern.description.startswith("Requires 0-1 years of experience.")
    assert enrich(intern).seniority.years_min == 0
    assert enrich(intern).location.countries == ["IN"]
    head = next(j for j in jobs if "GIFT City" in j.title)
    assert head.title.startswith("Principal Officer & Head")
    assert head.compensation == "INR 2,000,000 - 2,500,000 per year"


def test_keka_fetch_finds_the_portal_and_rejects_unknown_slugs(fixture):
    from kestrel.sources.base import BoardNotFound
    from kestrel.sources.keka import KekaSource

    guid = "52b9e3a9-ea8d-41a7-9b28-8375ab447ed4"
    shell = f"<script>fetch('/ats/documents/{guid}/careerportal/x.html')</script>"

    def handler(request):
        h, p = request.url.host, request.url.path
        if h == "nobody.keka.com":
            return httpx.Response(302, headers={"location": "https://www.keka.com/"})
        if h == "www.keka.com":
            return httpx.Response(200, text="<html>marketing</html>")
        if p == "/careers/":
            return httpx.Response(200, text=shell)
        if p.endswith("/careerportalinfo"):
            return httpx.Response(200, json={"name": "Niyo Solutions Pvt. Ltd."})
        if p == f"/careers/api/embedjobs/default/active/{guid}":
            return httpx.Response(200, json=fixture("keka_niyo.json"))
        return httpx.Response(404)

    client = RetryingClient(httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True))
    got = KekaSource().fetch_board(client, "niyo")
    assert len(got.jobs) == 3 and got.jobs[0].company == "Niyo Solutions"
    with pytest.raises(BoardNotFound):
        KekaSource().fetch_board(client, "nobody")


def test_keka_urls_resolve():
    from kestrel.urls import parse_ats_url, resolve_url

    ref = parse_ats_url("https://niyo.keka.com/careers/jobdetails/140001")
    assert (ref.source, ref.slug, ref.job_id) == ("keka", "niyo", "140001")
    assert resolve_url("https://niyo.keka.com/careers/jobdetails/140001").apply_method == "keka_form"
    assert parse_ats_url("https://www.keka.com/careers") is None
