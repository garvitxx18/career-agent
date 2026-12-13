"""Job location strings -> ISO country codes, for work-authorization answers.

Conservative: only names and big cities we are sure of. Regions ("EMEA", "APAC", "Worldwide") and bare
"Remote" give no country, so the question goes to the owner rather than being guessed.
"""

from __future__ import annotations

import re

_COUNTRIES: dict[str, tuple[str, ...]] = {
    "IN": (
        "india",
        "bangalore",
        "bengaluru",
        "pune",
        "mumbai",
        "hyderabad",
        "chennai",
        "delhi",
        "new delhi",
        "gurgaon",
        "gurugram",
        "noida",
        "kolkata",
        "ahmedabad",
    ),
    "US": (
        "united states",
        "usa",
        "u s",
        "us",
        "new york",
        "san francisco",
        "seattle",
        "austin",
        "boston",
        "chicago",
        "los angeles",
        "denver",
        "atlanta",
    ),
    "CA": ("canada", "toronto", "vancouver", "montreal", "ottawa", "waterloo"),
    "GB": ("united kingdom", "uk", "england", "scotland", "london", "manchester", "edinburgh"),
    "IE": ("ireland", "dublin"),
    "DE": ("germany", "berlin", "munich", "hamburg", "frankfurt"),
    "NL": ("netherlands", "amsterdam", "rotterdam"),
    "PL": ("poland", "warsaw", "krakow", "wroclaw"),
    "FR": ("france", "paris"),
    "ES": ("spain", "madrid", "barcelona"),
    "PT": ("portugal", "lisbon"),
    "SG": ("singapore",),
    "AE": ("united arab emirates", "uae", "dubai", "abu dhabi"),
    "AU": ("australia", "sydney", "melbourne"),
    "JP": ("japan", "tokyo"),
    "BR": ("brazil", "sao paulo"),
    "MX": ("mexico", "mexico city"),
    "IL": ("israel", "tel aviv"),
}
_PATTERNS = {
    code: re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b") for code, names in _COUNTRIES.items()
}


def countries_from_locations(locations: list[str]) -> set[str]:
    """Every country named in the locations. Empty set = unknown (remote/region-only/unrecognised)."""
    found: set[str] = set()
    for loc in locations:
        text = re.sub(r"[^a-z]+", " ", loc.lower())
        for code, pat in _PATTERNS.items():
            if pat.search(text):
                found.add(code)
    return found
