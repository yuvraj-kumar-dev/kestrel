"""1.5-13: any job link resolves to its canonical ATS posting, or to EXTERNAL/assisted."""

import pytest

from jobpilot.sources.greenhouse import GreenhouseSource
from jobpilot.sources.recruitee import RecruiteeSource
from jobpilot.sources.workable import WorkableSource
from jobpilot.store import Store
from jobpilot.urls import resolve_url

U = "0d6b4e2a-6f1c-4a8e-9b3d-2f5e7c9a1b4d"

# url, apply_method, source, slug, job_id
CASES = [
    ("https://boards.greenhouse.io/stripe/jobs/6012345", "greenhouse_form", "greenhouse", "stripe", "6012345"),
    ("https://job-boards.greenhouse.io/stripe/jobs/6012345?gh_src=abc", "greenhouse_form", "greenhouse", "stripe",
     "6012345"),
    ("https://job-boards.eu.greenhouse.io/acme/jobs/4001", "greenhouse_form", "greenhouse", "acme", "4001"),
    ("https://boards.greenhouse.io/embed/job_app?for=stripe&token=6012345", "greenhouse_form", "greenhouse",
     "stripe", "6012345"),
    ("https://boards-api.greenhouse.io/v1/boards/stripe/jobs/6012345", "greenhouse_form", "greenhouse", "stripe",
     "6012345"),
    ("https://stripe.com/jobs/listing/engineer/6012345?gh_jid=6012345", "greenhouse_form", "greenhouse", "",
     "6012345"),
    (f"https://jobs.lever.co/palantir/{U}", "lever_form", "lever", "palantir", U),
    (f"https://jobs.lever.co/palantir/{U}/apply?lever-source=LinkedIn", "lever_form", "lever", "palantir", U),
    (f"https://jobs.eu.lever.co/acme/{U}", "lever_form", "lever", "eu:acme", U),
    (f"https://api.lever.co/v0/postings/palantir/{U}", "lever_form", "lever", "palantir", U),
    (f"https://jobs.ashbyhq.com/openai/{U}", "ashby_form", "ashby", "openai", U),
    (f"https://jobs.ashbyhq.com/openai/{U}/application?utm_source=x", "ashby_form", "ashby", "openai", U),
    ("https://jobs.smartrecruiters.com/BoschGroup/744000012345678-software-engineer", "smartrecruiters_form",
     "smartrecruiters", "BoschGroup", "744000012345678"),
    ("https://careers.smartrecruiters.com/BoschGroup/744000012345678", "smartrecruiters_form", "smartrecruiters",
     "BoschGroup", "744000012345678"),
    ("https://api.smartrecruiters.com/v1/companies/BoschGroup/postings/744000012345678", "smartrecruiters_form",
     "smartrecruiters", "BoschGroup", "744000012345678"),
    ("https://channable.recruitee.com/o/senior-engineering-manager-google", "recruitee_form", "recruitee",
     "channable", "senior-engineering-manager-google"),
    ("https://apply.workable.com/huggingface/j/81B46579FE/", "workable_form", "workable", "huggingface",
     "81B46579FE"),
    ("https://apply.workable.com/huggingface/j/81B46579FE/apply", "workable_form", "workable", "huggingface",
     "81B46579FE"),
    ("https://apply.workable.com/j/81B46579FE", "workable_form", "workable", "", "81B46579FE"),
    ("https://huggingface.workable.com/j/81B46579FE", "workable_form", "workable", "huggingface", "81B46579FE"),
    ("https://personio.jobs.personio.de/job/1234567?display=en", "personio_form", "personio", "personio",
     "1234567"),
    ("acme.jobs.personio.com/job/42", "personio_form", "personio", "acme", "42"),
    # board pages without a job: still canonical boards
    ("https://boards.greenhouse.io/stripe", "greenhouse_form", "greenhouse", "stripe", None),
    ("https://jobs.lever.co/palantir", "lever_form", "lever", "palantir", None),
    # assisted and external
    ("https://acme.wd5.myworkdayjobs.com/en-US/careers/job/Remote/Engineer_R123", "workday_assisted", None, None,
     None),
    ("https://www.indeed.com/viewjob?jk=abc123def456", "indeed_assisted", None, None, None),
    ("https://uk.indeed.com/jobs?q=python&vjk=abc123", "indeed_assisted", None, None, None),
    ("https://www.linkedin.com/jobs/view/3912345678/", "external", None, None, None),
    ("https://www.glassdoor.com/job-listing/x-JV_IC1.htm", "external", None, None, None),
    ("https://careers.example.com/jobs/123", "external", None, None, None),
    ("https://apply.workable.com/api/v3/jobs", "external", None, None, None),
    ("not a url at all", "external", None, None, None),
]


@pytest.mark.parametrize("url,method,source,slug,job", CASES)
def test_resolve_table(url, method, source, slug, job):
    r = resolve_url(url)
    assert r.apply_method == method
    if source is None:
        assert r.ats is None
    else:
        assert (r.ats.source, r.ats.slug, r.ats.job_id) == (source, slug, job)
    assert r.job_key is None


def test_table_size():
    assert len(CASES) >= 25


@pytest.fixture
def store(tmp_path, fixture):
    s = Store(tmp_path / "t.db")
    s.upsert(GreenhouseSource().parse("stripe", fixture("greenhouse_stripe.json")))
    s.upsert(RecruiteeSource().parse("channable", fixture("recruitee_channable.json")))
    s.upsert(WorkableSource().parse("huggingface", fixture("workable_huggingface.json")))
    yield s
    s.close()


def test_lookup_by_external_id(store):
    row = store.db.execute("SELECT * FROM jobs WHERE source='greenhouse' LIMIT 1").fetchone()
    r = resolve_url(f"https://job-boards.greenhouse.io/stripe/jobs/{row['external_id']}", store.find_posting)
    assert r.job_key == row["id"]
    # company-site link with only gh_jid
    r = resolve_url(f"https://stripe.com/jobs/listing/x/{row['external_id']}?gh_jid={row['external_id']}",
                    store.find_posting)
    assert r.job_key == row["id"] and "matched by job id" in r.note


def test_lookup_id_is_not_a_prefix_match(store):
    row = store.db.execute("SELECT * FROM jobs WHERE source='greenhouse' LIMIT 1").fetchone()
    r = resolve_url(f"https://boards.greenhouse.io/stripe/jobs/{row['external_id'][:-1]}", store.find_posting)
    assert r.job_key is None


def test_lookup_workable_shortcode_without_company(store):
    r = resolve_url("https://apply.workable.com/j/81B46579FE", store.find_posting)
    assert r.job_key and r.job_key.startswith("workable:huggingface:")


def test_lookup_recruitee_offer_slug_and_custom_domain(store):
    r = resolve_url("https://channable.recruitee.com/o/senior-engineering-manager-google", store.find_posting)
    assert r.job_key == "recruitee:channable:2886148"
    r = resolve_url("https://jobs.channable.com/o/senior-engineering-manager-google/", store.find_posting)
    assert r.job_key == "recruitee:channable:2886148" and r.apply_method == "recruitee_form"


def test_unknown_job_on_known_board(store):
    r = resolve_url("https://boards.greenhouse.io/stripe/jobs/1", store.find_posting)
    assert r.job_key is None and r.ats.board == "greenhouse:stripe"
