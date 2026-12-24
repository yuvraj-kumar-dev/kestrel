"""Small, explicit geography tables. Deliberately not a gazetteer: extend when a real posting needs it."""

from __future__ import annotations

import re

COUNTRIES: dict[str, str] = {
    "united states": "US", "united states of america": "US", "usa": "US", "us": "US", "u.s.": "US",
    "u.s.a.": "US", "america": "US",
    "canada": "CA", "mexico": "MX", "brazil": "BR", "argentina": "AR", "chile": "CL", "colombia": "CO",
    "peru": "PE", "uruguay": "UY", "costa rica": "CR",
    "united kingdom": "GB", "uk": "GB", "u.k.": "GB", "great britain": "GB", "england": "GB", "scotland": "GB",
    "wales": "GB", "northern ireland": "GB",
    "ireland": "IE", "germany": "DE", "france": "FR", "spain": "ES", "portugal": "PT", "italy": "IT",
    "netherlands": "NL", "the netherlands": "NL", "belgium": "BE", "luxembourg": "LU", "switzerland": "CH",
    "austria": "AT", "poland": "PL", "czech republic": "CZ", "czechia": "CZ", "sweden": "SE", "norway": "NO",
    "denmark": "DK", "finland": "FI", "iceland": "IS", "estonia": "EE", "latvia": "LV", "lithuania": "LT",
    "romania": "RO", "bulgaria": "BG", "greece": "GR", "hungary": "HU", "croatia": "HR", "slovakia": "SK",
    "slovenia": "SI", "serbia": "RS", "ukraine": "UA", "turkey": "TR", "türkiye": "TR", "israel": "IL",
    "united arab emirates": "AE", "uae": "AE", "saudi arabia": "SA", "qatar": "QA", "egypt": "EG",
    "south africa": "ZA", "nigeria": "NG", "kenya": "KE", "morocco": "MA",
    "india": "IN", "singapore": "SG", "japan": "JP", "south korea": "KR", "korea": "KR", "china": "CN",
    "hong kong": "HK", "taiwan": "TW", "australia": "AU", "new zealand": "NZ", "indonesia": "ID",
    "malaysia": "MY", "kuwait": "KW", "bahrain": "BH", "oman": "OM", "jordan": "JO",
    "philippines": "PH", "thailand": "TH", "vietnam": "VN", "pakistan": "PK",
}

# ISO-2 codes accepted on their own (upper case in the posting), e.g. "London, GB".
ISO2 = set(COUNTRIES.values())

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA",
    "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}
US_STATE_NAMES = {
    "california", "new york", "washington", "texas", "massachusetts", "illinois", "colorado", "georgia",
    "florida", "oregon", "virginia", "north carolina", "pennsylvania", "new jersey", "utah", "arizona",
    "michigan", "minnesota", "ohio", "tennessee", "maryland", "wisconsin", "missouri",
}
CA_PROVINCES = {"on": "ontario", "bc": "british columbia", "qc": "quebec", "ab": "alberta"}
CA_PROVINCE_NAMES = {"ontario", "british columbia", "quebec", "alberta", "nova scotia", "manitoba"}

# canonical city name -> country
CITIES: dict[str, str] = {
    "new york": "US", "san francisco": "US", "seattle": "US", "los angeles": "US", "chicago": "US",
    "boston": "US", "austin": "US", "denver": "US", "atlanta": "US", "washington": "US", "palo alto": "US",
    "mountain view": "US", "menlo park": "US", "sunnyvale": "US", "san jose": "US", "san mateo": "US",
    "redwood city": "US", "san diego": "US", "miami": "US", "dallas": "US", "houston": "US", "phoenix": "US",
    "portland": "US", "philadelphia": "US", "pittsburgh": "US", "salt lake city": "US", "minneapolis": "US",
    "detroit": "US", "nashville": "US", "raleigh": "US", "boulder": "US", "irvine": "US", "oakland": "US",
    "toronto": "CA", "vancouver": "CA", "montreal": "CA", "ottawa": "CA", "waterloo": "CA", "calgary": "CA",
    "london": "GB", "manchester": "GB", "edinburgh": "GB", "cambridge": "GB", "bristol": "GB",
    "dublin": "IE", "berlin": "DE", "munich": "DE", "hamburg": "DE", "frankfurt": "DE", "paris": "FR",
    "amsterdam": "NL", "madrid": "ES", "barcelona": "ES", "lisbon": "PT", "milan": "IT", "rome": "IT",
    "zurich": "CH", "geneva": "CH", "vienna": "AT", "warsaw": "PL", "krakow": "PL", "prague": "CZ",
    "stockholm": "SE", "oslo": "NO", "copenhagen": "DK", "helsinki": "FI", "brussels": "BE", "tel aviv": "IL",
    "dubai": "AE", "bengaluru": "IN", "bangalore": "IN", "mumbai": "IN", "delhi": "IN", "new delhi": "IN",
    "gurgaon": "IN", "gurugram": "IN", "hyderabad": "IN", "pune": "IN", "chennai": "IN", "noida": "IN",
    "singapore": "SG", "tokyo": "JP", "seoul": "KR", "sydney": "AU", "melbourne": "AU", "auckland": "NZ",
    "hong kong": "HK", "shanghai": "CN", "beijing": "CN", "taipei": "TW", "jakarta": "ID",
    "mexico city": "MX", "sao paulo": "BR", "são paulo": "BR", "buenos aires": "AR", "bogota": "CO",
    "santiago": "CL", "south san francisco": "US", "honolulu": "US", "abu dhabi": "AE", "bucharest": "RO",
    "cluj-napoca": "RO", "kuwait city": "KW", "lagos": "NG", "nairobi": "KE", "cape town": "ZA", "johannesburg": "ZA",
}
CITY_ALIASES = {
    "nyc": "new york", "new york city": "new york", "sf": "san francisco", "sf bay area": "san francisco",
    "bay area": "san francisco", "san francisco bay area": "san francisco", "la": "los angeles",
    "washington dc": "washington", "washington d.c": "washington", "d.c": "washington", "dc": "washington",
    "bangalore": "bengaluru", "gurgaon": "gurugram", "são paulo": "sao paulo", "zürich": "zurich",
    "münchen": "munich", "kraków": "krakow", "bogotá": "bogota", "montréal": "montreal",
    "lisboa": "lisbon", "cdmx": "mexico city", "ciudad de méxico": "mexico city", "tor": "toronto",
    "new york metropolitan area": "new york", "new york city metropolitan area": "new york",
    "los angeles metropolitan area": "los angeles",
    # office codes seen in real postings
    "sea": "seattle", "chi": "chicago", "atl": "atlanta", "sfo": "san francisco", "lon": "london",
}

EU = {"AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV", "LT",
      "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE"}
EUROPE = EU | {"GB", "CH", "NO", "IS", "RS", "UA", "TR"}
REGIONS: dict[str, set[str]] = {
    "EU": EU,
    "EUROPE": EUROPE,
    "EMEA": EUROPE | {"IL", "AE", "SA", "QA", "EG", "ZA", "NG", "KE", "MA"},
    "APAC": {"IN", "SG", "JP", "KR", "CN", "HK", "TW", "AU", "NZ", "ID", "MY", "PH", "TH", "VN", "PK"},
    "LATAM": {"MX", "BR", "AR", "CL", "CO", "PE", "UY", "CR"},
    "NA": {"US", "CA"},
    "AMERICAS": {"US", "CA", "MX", "BR", "AR", "CL", "CO", "PE", "UY", "CR"},
    "ANZ": {"AU", "NZ"},
    "DACH": {"DE", "AT", "CH"},
    "NORDICS": {"SE", "NO", "DK", "FI", "IS"},
    "BENELUX": {"BE", "NL", "LU"},
    "UK": {"GB"},
}
REGION_NAMES = {
    "eu": "EU", "european union": "EU", "europe": "EUROPE", "emea": "EMEA", "apac": "APAC", "asia pacific": "APAC",
    "asia-pacific": "APAC", "latam": "LATAM", "latin america": "LATAM", "north america": "NA", "americas": "AMERICAS",
    "anz": "ANZ", "dach": "DACH", "nordics": "NORDICS", "benelux": "BENELUX", "amer": "AMERICAS",
    "global": "GLOBAL", "worldwide": "GLOBAL", "anywhere": "GLOBAL",
}


def expand(codes) -> set[str]:
    """Regions and countries -> set of ISO-2 countries."""
    out: set[str] = set()
    for c in codes:
        c = c.upper()
        out |= REGIONS.get(c, {c})
    return out


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip(" \t-–—,.()").lower())


def resolve_place(part: str) -> tuple[str, str | None, str | None]:
    """One comma-free place name -> (kind, value, country). kind: city|country|region|state|unknown."""
    raw = part.strip(" \t-–—,()")
    low = _clean(raw)
    if not low:
        return "unknown", None, None
    if raw.isupper() and raw in ISO2 and len(raw) == 2:
        return "country", raw, raw
    if low in REGION_NAMES:
        return "region", REGION_NAMES[low], None
    if low in CITY_ALIASES:
        low = CITY_ALIASES[low]
    if low in CITIES:
        return "city", low.title(), CITIES[low]
    if low in COUNTRIES:
        return "country", COUNTRIES[low], COUNTRIES[low]
    if raw.upper() in US_STATES and len(raw) == 2 and raw.isupper():
        return "state", raw, "US"
    if low in US_STATE_NAMES:
        return "state", low.title(), "US"
    if low in CA_PROVINCES or low in CA_PROVINCE_NAMES:
        return "state", CA_PROVINCES.get(low, low).title(), "CA"
    return "unknown", raw, None
