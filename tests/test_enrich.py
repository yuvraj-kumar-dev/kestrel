"""Table-driven tests for deterministic enrichment.

Strings marked REAL were copied from public postings (fixtures or the 2026-12-24 live sample of
Stripe, Airbnb, Ramp, OpenAI and Palantir boards). SYNTHETIC ones cover phrasings the sample lacked.
"""

import pytest

from kestrel.enrich import enrich
from kestrel.enrich.comp import parse_comp_text
from kestrel.enrich.eligibility import extract_clearance, extract_seniority, extract_sponsorship
from kestrel.enrich.location import parse_location
from kestrel.sources.ashby import AshbySource
from kestrel.sources.greenhouse import GreenhouseSource
from kestrel.sources.lever import LeverSource

# (location string, workplace_type, expected cities, countries, remote, remote_regions)   all REAL strings
LOCATIONS = [
    ("San Francisco", "", ["San Francisco"], ["US"], False, []),
    ("New York, NY", "", ["New York"], ["US"], False, []),
    ("San Francisco, CA", "", ["San Francisco"], ["US"], False, []),
    ("Washington, D.C.", "", ["Washington"], ["US"], False, []),
    ("London, United Kingdom", "", ["London"], ["GB"], False, []),
    ("London, UK", "", ["London"], ["GB"], False, []),
    ("Tokyo, Japan", "", ["Tokyo"], ["JP"], False, []),
    ("New York, NY (HQ) / San Francisco, CA", "", ["New York", "San Francisco"], ["US"], False, []),
    ("San Francisco / New York City", "", ["San Francisco", "New York"], ["US"], False, []),
    ("Bengaluru", "", ["Bengaluru"], ["IN"], False, []),
    ("Bangalore", "", ["Bengaluru"], ["IN"], False, []),
    ("United States", "", [], ["US"], False, []),
    ("US - Remote", "", [], [], True, ["US"]),
    ("US-Remote", "", [], [], True, ["US"]),
    ("US Remote", "", [], [], True, ["US"]),
    ("Ontario - Remote", "", [], [], True, ["CA"]),
    ("San Francisco / US - Remote", "", ["San Francisco"], ["US"], True, ["US"]),
    ("New York, NY (HQ) / San Francisco, CA / Remote (US)", "", ["New York", "San Francisco"], ["US"], True, ["US"]),
    ("US / Canada", "", [], ["US", "CA"], False, []),
    ("Dublin or Germany (Berlin or Remote)", "", ["Dublin", "Berlin"], ["IE", "DE"], True, ["IE", "DE"]),
    ("Munich, Germany", "", ["Munich"], ["DE"], False, []),
    ("Toronto, ON", "", ["Toronto"], ["CA"], False, []),
    ("Mexico City, Mexico", "", ["Mexico City"], ["MX"], False, []),
    ("Seoul, South Korea", "", ["Seoul"], ["KR"], False, []),
    ("São Paulo", "", ["Sao Paulo"], ["BR"], False, []),
    ("Singapore, Singapore", "hybrid", ["Singapore"], ["SG"], False, []),
    ("N/A", "", [], [], False, []),
    ("San Francisco, New-York, Seattle", "", ["San Francisco", "New York", "Seattle"], ["US"], False, []),
    ("NYC-Privy", "", ["New York"], ["US"], False, []),
    ("US- Chicago", "", ["Chicago"], ["US"], False, []),
    ("SEA", "", ["Seattle"], ["US"], False, []),
    # SYNTHETIC
    ("Remote, EMEA", "", [], [], True, ["EMEA"]),
    ("Remote - Worldwide", "", [], [], True, []),
]


@pytest.mark.parametrize(("text", "wt", "cities", "countries", "remote", "regions"), LOCATIONS)
def test_location(text, wt, cities, countries, remote, regions):
    info = parse_location(text, wt)
    assert info.cities == cities
    assert info.countries == countries
    assert info.remote is remote
    assert info.remote_regions == regions


def test_location_scope_and_flags():
    assert parse_location("Remote - Worldwide").remote_scope == "global"
    # a bare "Remote" names no geography: unknown, not global (STAGE1_REVIEW B2c)
    assert parse_location("Remote").remote_scope == "unknown" and parse_location("Remote").confidence < 0.5
    assert parse_location("Singapore, Singapore", "hybrid").hybrid
    # Ashby: isRemote with an explicit Hybrid workplace type is hybrid, not remote (REAL fixture case)
    assert not parse_location("San Francisco", "hybrid", remote_flag=True).remote
    assert parse_location("San Francisco", "", remote_flag=True).remote_regions == ["US"]


# (text, min, max, currency, period)
COMP = [
    # REAL
    ("The annual US base salary range for this role is $170,400 – $255,700", 170400, 255700, "USD", "year"),
    ("The estimated salary range for this position is estimated to be $135,000 - $200,000/year",
     135000, 200000, "USD", "year"),
    ("The salary range for this position is estimated to be $28/hour to $47/hour", 28, 47, "USD", "hour"),
    ("Of this OTE amount, the annual gross base salary range is €50,400 to €58,400", 50400, 58400, "EUR", "year"),
    ("Of this OTE amount, the annual gross base salary range is €78,400 to €92,000", 78400, 92000, "EUR", "year"),
    ("$207K – $285K • Offers Equity", 207000, 285000, "USD", "year"),
    ("$380K – $500K • Offers Equity", 380000, 500000, "USD", "year"),
    # SYNTHETIC
    ("Base salary: $150-190k", 150000, 190000, "USD", "year"),
    ("Salary £70.000 - £85.000 per annum", 70000, 85000, "GBP", "year"),
    ("Salary range ₹30,00,000 - ₹45,00,000 per year", 3_000_000, 4_500_000, "INR", "year"),
    ("Pay range: $150,000—$190,000 USD", 150000, 190000, "USD", "year"),
]
NOT_COMP = [
    # REAL
    "Our Commercial segment includes businesses typically processing $20M–$50M in annual payment volume",
    "The Sales team has been tasked with attacking a $100B market opportunity",
    "Annual learning & development stipend ($1,500 USD equivalent per year)",
    "The annual US base salary range for this role is [TBD: L4 range from Recruiting]",
]


@pytest.mark.parametrize(("text", "lo", "hi", "cur", "period"), COMP)
def test_comp(text, lo, hi, cur, period):
    c = parse_comp_text(text, require_context="Offers" not in text)
    assert (c.min, c.max, c.currency, c.period) == (lo, hi, cur, period)


@pytest.mark.parametrize("text", NOT_COMP)
def test_not_comp(text):
    assert parse_comp_text(text) is None


def test_comp_envelope_and_annualizing():
    text = "Salary range: $150,000 - $180,000 in Seattle; salary range $130,000 - $160,000 elsewhere"
    c = parse_comp_text(text)
    assert (c.annual_min, c.annual_max) == (130000, 180000)
    assert parse_comp_text("Hourly pay $28/hour to $47/hour").annual_max == 47 * 2080
    assert parse_comp_text("Salary range C$120,000 - C$140,000").currency == "CAD"
    assert parse_comp_text("Salary range $120,000 - $140,000", country_hint="CA").currency == "CAD"


SPONSORSHIP = [
    # REAL business uses of "sponsor": must stay unknown
    ("Navigate complex stakeholder ecosystems, building consensus between commercial sponsors, technical teams",
     "unknown"),
    ("Be the Technical Sponsor on key deals for Stripe's Hunter Team", "unknown"),
    ("You'll work with key banking and network partners that provide bank identification number (BIN) sponsorship",
     "unknown"),
    ("Experience in sports marketing, sponsorship activations, or brand-in-culture work", "unknown"),
    ("You're a consultative salesperson who builds executive sponsorship", "unknown"),
    ("Palantir is particularly interested in applicants who have a current right to work in Singapore", "unknown"),
    # REAL visa statements
    ("Please note we are unable to provide relocation or visa sponsorship for this position.", "no"),
    ("Candidates must be based in Tokyo, Japan, and able to work there without visa sponsorship or relocation "
     "assistance.", "no"),
    ("Visa sponsorship is not available for this position", "no"),
    # SYNTHETIC visa statements
    ("We are unable to sponsor visas for this role.", "no"),
    ("Candidates must be authorized to work in the US without the need for current or future visa sponsorship.",
     "no"),
    ("This position is not eligible for visa sponsorship.", "no"),
    ("Visa sponsorship is not available for this position.", "no"),
    ("We do not offer H-1B sponsorship at this time.", "no"),
    ("Visa sponsorship is available for this position.", "yes"),
    ("We can sponsor visas and support relocation.", "yes"),
    ("We are able to provide immigration sponsorship for qualified candidates.", "yes"),
]


@pytest.mark.parametrize(("text", "status"), SPONSORSHIP)
def test_sponsorship(text, status):
    assert extract_sponsorship(text).status == status


CLEARANCE = [
    # REAL
    ("- Active US Security clearance, or eligibility and willingness to obtain a US Security clearance is "
     "beneficial but not necessary", "preferred"),
    ("- Active UK Security clearance, or eligibility and willingness to obtain a UK Security clearance is "
     "beneficial, but not necessary", "preferred"),
    ("- Eligibility and willingness to obtain a US Security clearance", "required"),
    ("- An active security clearance (or ability and willingness to obtain one)", "required"),
    ("- Active US Security Clearance at or above the Top Secret level.", "required"),
    ("- For USG: An active U.S. security clearance, or eligibility and willingness to obtain one, is required",
     "required"),
    ("• Security clearance or the ability to obtain a clearance", "required"),
    # SYNTHETIC
    ("Must be a U.S. citizen.", "required"),
    ("Active TS/SCI with polygraph.", "required"),
    ("No security clearance is required for this role.", "none"),
    ("Help customers with customs clearance for imports.", "none"),
]


@pytest.mark.parametrize(("text", "status"), CLEARANCE)
def test_clearance(text, status):
    assert extract_clearance(text).status == status


SENIORITY = [
    # REAL titles
    ("Staff Data Scientist, Marketplace Intelligence and Forecasting", "staff"),
    ("Senior Staff Data Scientist - Community Engagement (Inference)", "staff"),
    ("Founding Data Scientist Lead, Forward Deployed Engineering", "lead"),
    ("Senior Support Engineer - Dublin", "senior"),
    ("Technical Program Manager, Compute Infrastructure", None),
    ("Account Executive, AI Sales", None),
    ("Administrative Business Partner", None),
    ("Data Engineer, People Innovation Labs", None),
    # SYNTHETIC
    ("Sr. Data Engineer", "senior"),
    ("Software Engineer II", "mid"),
    ("Data Engineer I", "junior"),
    ("Engineering Manager, Data Platform", "manager"),
    ("Director of Data", "director"),
    ("Head of Analytics", "director"),
    ("VP, Engineering", "vp"),
    ("Principal Engineer", "principal"),
    ("Software Engineering Intern", "intern"),
]


@pytest.mark.parametrize(("title", "level"), SENIORITY)
def test_seniority(title, level):
    assert extract_seniority(title, "").level == level


YEARS = [
    # REAL
    ("- 7+ years of sales experience, preferably selling a technical product", 7),
    ("- 8+ years of sales experience\n- 2+ years leading complex sales cycles", 8),
    ("- Have at least 5 years of software engineering experience in backend and data systems", 5),
    ("- Have 4+ years in data infrastructure engineering OR", 4),
    # SYNTHETIC
    ("3-5 years of experience with Python", 3),
    ("Founded 12 years ago, we now serve millions.", None),
]


@pytest.mark.parametrize(("text", "years"), YEARS)
def test_years(text, years):
    assert extract_seniority("", text).years_min == years


def test_fixture_jobs_enrich_end_to_end(fixture):
    gh = GreenhouseSource().parse("stripe", fixture("greenhouse_stripe.json"))
    lv = LeverSource().parse("palantir", fixture("lever_palantir.json"))
    ab = AshbySource().parse("openai", fixture("ashby_openai.json"))

    tpm = enrich(ab[0])  # Technical Program Manager, structured Ashby comp
    assert (tpm.comp.source, tpm.comp.annual_min, tpm.comp.currency) == ("structured", 207000, "USD")
    assert tpm.location.countries == ["US"] and tpm.posted_at_source == "publishedAt"

    ny = next(j for j in lv if j.title.startswith("Backend") and "New York" in j.location)
    e = enrich(ny)
    assert e.comp.annual_max == 200000 and e.comp.source == "description"
    assert e.clearance.status in ("preferred", "required") and e.location.hybrid
    assert e.location.countries == ["US"]

    assert all(enrich(j).posted_at_source == "first_published" for j in gh)
    assert enrich(gh[0]).seniority.years_min == 7
