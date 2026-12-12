"""Canonical region aliases shared by pool and share.

The pool currently owns the production implementation.  This copy is the
Phase 1 compatibility package; both services switch to it in Phase 3.
"""

from __future__ import annotations

from typing import Optional

REGION_ALIASES = {
    "hongkong": "hk", "hong-kong": "hk", "hong_kong": "hk",
    "tokyo": "jp", "osaka": "jp", "japan": "jp",
    "singapore": "sg", "germany": "de",
    "netherlands": "nl", "amsterdam": "nl", "india": "in",
    "france": "fr", "italy": "it", "taiwan": "tw", "china": "cn",
    "russia": "ru", "australia": "au", "united-kingdom": "gb",
    "united_kingdom": "gb", "uk": "gb", "britain": "gb", "korea": "kr",
    "south-korea": "kr", "south_korea": "kr", "vietnam": "vn",
    "switzerland": "ch", "norway": "no", "canada": "ca", "brazil": "br",
    "mexico": "mx", "turkey": "tr", "poland": "pl", "sweden": "se",
    "finland": "fi", "spain": "es", "malaysia": "my", "thailand": "th",
    "indonesia": "id", "philippines": "ph", "romania": "ro", "ukraine": "ua",
    "ireland": "ie", "austria": "at", "belgium": "be", "denmark": "dk",
    "czech": "cz", "israel": "il", "argentina": "ar", "chile": "cl",
    "colombia": "co", "peru": "pe", "south-africa": "za", "uae": "ae",
    "united-states": "us", "united_states": "us", "usa": "us",
}

_US_SUBREGIONS = frozenset({"us", "us-west", "us-east", "us-central"})


def canonical_region(value: Optional[str]) -> str:
    """Normalize known long country/city names to the pool ISO vocabulary."""
    normalized = (value or "").strip().lower()
    return REGION_ALIASES.get(normalized, normalized)


def regions_match(requested: Optional[str], actual: Optional[str]) -> bool:
    """Compare regions, allowing generic US to match an explicit US bucket."""
    requested_canonical = canonical_region(requested)
    actual_canonical = canonical_region(actual)
    if not requested_canonical or not actual_canonical:
        return requested_canonical == actual_canonical
    if requested_canonical == actual_canonical:
        return True
    return requested_canonical == "us" and actual_canonical in _US_SUBREGIONS
