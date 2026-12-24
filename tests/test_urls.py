import pytest

from jobpilot.urls import parse_ats_url

CASES = [
    # (url, source, slug, job id)
    ("https://job-boards.greenhouse.io/stripe", "greenhouse", "stripe", None),
    ("https://boards.greenhouse.io/stripe/jobs/8332467", "greenhouse", "stripe", "8332467"),
    ("https://job-boards.greenhouse.io/airbnb/jobs/8485116?gh_src=abc", "greenhouse", "airbnb", "8485116"),
    ("https://job-boards.eu.greenhouse.io/acme/jobs/4012345", "greenhouse", "acme", "4012345"),
    ("https://boards.greenhouse.io/embed/job_board?for=figma", "greenhouse", "figma", None),
    ("https://boards.greenhouse.io/embed/job_app?for=figma&token=5123456", "greenhouse", "figma", "5123456"),
    ("https://boards-api.greenhouse.io/v1/boards/stripe/jobs/8332467", "greenhouse", "stripe", "8332467"),
    ("https://jobs.lever.co/palantir", "lever", "palantir", None),
    ("https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd", "lever", "palantir",
     "6ed76ce8-4156-4b60-b120-403538bd66cd"),
    ("https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd/apply", "lever", "palantir",
     "6ed76ce8-4156-4b60-b120-403538bd66cd"),
    ("https://jobs.eu.lever.co/acme/6ed76ce8-4156-4b60-b120-403538bd66cd", "lever", "eu:acme",
     "6ed76ce8-4156-4b60-b120-403538bd66cd"),
    ("jobs.ashbyhq.com/openai", "ashby", "openai", None),
    ("https://jobs.ashbyhq.com/openai/8fb1615c-34bf-47c4-a1d1-b7b2f836bbd3/application", "ashby", "openai",
     "8fb1615c-34bf-47c4-a1d1-b7b2f836bbd3"),
    ("https://jobs.ashbyhq.com/Notion%20Labs", "ashby", "Notion%20Labs", None),
    ("https://jobs.smartrecruiters.com/BoschGroup/744000168895640--vm", "smartrecruiters", "BoschGroup",
     "744000168895640"),
    ("https://careers.smartrecruiters.com/BoschGroup", "smartrecruiters", "BoschGroup", None),
    ("https://channable.recruitee.com/o/senior-engineering-manager-google", "recruitee", "channable",
     "senior-engineering-manager-google"),
    ("https://channable.recruitee.com/", "recruitee", "channable", None),
    ("https://apply.workable.com/huggingface/", "workable", "huggingface", None),
    ("https://apply.workable.com/huggingface/j/81B46579FE/", "workable", "huggingface", "81B46579FE"),
    ("https://huggingface.workable.com/j/81B46579FE", "workable", "huggingface", "81B46579FE"),
    ("https://personio.jobs.personio.de/job/2919702?display=en", "personio", "personio", "2919702"),
    ("https://acme.jobs.personio.com/", "personio", "acme", None),
]


@pytest.mark.parametrize(("url", "source", "slug", "job"), CASES)
def test_parse_ats_url(url, source, slug, job):
    ref = parse_ats_url(url)
    assert (ref.source, ref.slug, ref.job_id) == (source, slug, job)


@pytest.mark.parametrize("url", [
    "https://stripe.com/jobs/search?gh_jid=8332467",  # company site: no slug in the URL
    "https://careers.example.com/jobs/1",
    "https://www.linkedin.com/jobs/view/123",
    "https://jobs.lever.co/",
])
def test_unknown_urls(url):
    assert parse_ats_url(url) is None
