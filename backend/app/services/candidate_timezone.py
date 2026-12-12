"""A candidate's timezone from their location ("Chicago, Illinois, United States").

Candidate.timezone decides when automated messages may go out (9am-6pm candidate-local for
Thunder email). Every candidate used to keep the Asia/Kolkata backfill whatever their location, so
US candidates were emailed late at night. The location is read, most specific first:
  1. a US state or Canadian province (name or abbreviation) -> its main zone;
  2. a country with one zone (by name);
  3. a city that names an IANA zone ("Chicago" -> America/Chicago, "Sydney" -> Australia/Sydney).
None when the location says nothing usable: the current timezone is then kept.
"""
import re
from functools import lru_cache
from typing import Dict, Optional, Tuple

EASTERN, CENTRAL, MOUNTAIN, PACIFIC = "America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles"

# (abbreviation, name, zone): the zone most of the state or province uses
REGIONS = (
    ("AL", "Alabama", CENTRAL), ("AK", "Alaska", "America/Anchorage"), ("AZ", "Arizona", "America/Phoenix"),
    ("AR", "Arkansas", CENTRAL), ("CA", "California", PACIFIC), ("CO", "Colorado", MOUNTAIN),
    ("CT", "Connecticut", EASTERN), ("DE", "Delaware", EASTERN), ("DC", "District of Columbia", EASTERN),
    ("FL", "Florida", EASTERN), ("GA", "Georgia", EASTERN), ("HI", "Hawaii", "Pacific/Honolulu"),
    ("ID", "Idaho", MOUNTAIN), ("IL", "Illinois", CENTRAL), ("IN", "Indiana", EASTERN), ("IA", "Iowa", CENTRAL),
    ("KS", "Kansas", CENTRAL), ("KY", "Kentucky", EASTERN), ("LA", "Louisiana", CENTRAL), ("ME", "Maine", EASTERN),
    ("MD", "Maryland", EASTERN), ("MA", "Massachusetts", EASTERN), ("MI", "Michigan", EASTERN),
    ("MN", "Minnesota", CENTRAL), ("MS", "Mississippi", CENTRAL), ("MO", "Missouri", CENTRAL),
    ("MT", "Montana", MOUNTAIN), ("NE", "Nebraska", CENTRAL), ("NV", "Nevada", PACIFIC),
    ("NH", "New Hampshire", EASTERN), ("NJ", "New Jersey", EASTERN), ("NM", "New Mexico", MOUNTAIN),
    ("NY", "New York", EASTERN), ("NC", "North Carolina", EASTERN), ("ND", "North Dakota", CENTRAL),
    ("OH", "Ohio", EASTERN), ("OK", "Oklahoma", CENTRAL), ("OR", "Oregon", PACIFIC), ("PA", "Pennsylvania", EASTERN),
    ("RI", "Rhode Island", EASTERN), ("SC", "South Carolina", EASTERN), ("SD", "South Dakota", CENTRAL),
    ("TN", "Tennessee", CENTRAL), ("TX", "Texas", CENTRAL), ("UT", "Utah", MOUNTAIN), ("VT", "Vermont", EASTERN),
    ("VA", "Virginia", EASTERN), ("WA", "Washington", PACIFIC), ("WV", "West Virginia", EASTERN),
    ("WI", "Wisconsin", CENTRAL), ("WY", "Wyoming", MOUNTAIN),
    ("ON", "Ontario", "America/Toronto"), ("QC", "Quebec", "America/Toronto"), ("BC", "British Columbia", "America/Vancouver"),
    ("AB", "Alberta", "America/Edmonton"), ("MB", "Manitoba", "America/Winnipeg"), ("SK", "Saskatchewan", "America/Regina"),
    ("NS", "Nova Scotia", "America/Halifax"), ("NB", "New Brunswick", "America/Moncton"),
    ("NL", "Newfoundland and Labrador", "America/St_Johns"), ("PE", "Prince Edward Island", "America/Halifax"),
)
# Countries with one zone, by the names people write
SINGLE_ZONE_COUNTRIES = {
    "india": "Asia/Kolkata", "united kingdom": "Europe/London", "uk": "Europe/London", "england": "Europe/London",
    "ireland": "Europe/Dublin", "singapore": "Asia/Singapore", "united arab emirates": "Asia/Dubai",
    "uae": "Asia/Dubai", "philippines": "Asia/Manila", "sri lanka": "Asia/Colombo", "germany": "Europe/Berlin",
    "france": "Europe/Paris", "netherlands": "Europe/Amsterdam", "poland": "Europe/Warsaw", "japan": "Asia/Tokyo",
    "south africa": "Africa/Johannesburg", "malaysia": "Asia/Kuala_Lumpur", "qatar": "Asia/Qatar",
    "saudi arabia": "Asia/Riyadh", "israel": "Asia/Jerusalem", "switzerland": "Europe/Zurich",
}
# Abbreviations that are also words or countries: only taken as a region next to its country
AMBIGUOUS_ABBREVIATIONS = {"IN", "OR", "ME", "DE", "CA", "PA", "MA", "LA", "OK", "HI", "ID", "AL", "GA"}
NORTH_AMERICA = {"united states", "usa", "us", "united states of america", "america", "canada"}


@lru_cache(maxsize=1)
def _region_zones() -> Dict[str, str]:
    zones = {}
    for abbreviation, name, zone in REGIONS:
        zones[name.lower()] = zone
        zones[abbreviation.lower()] = zone
    return zones


@lru_cache(maxsize=1)
def _city_zones() -> Dict[str, str]:
    from zoneinfo import available_timezones

    cities = {}
    for zone in available_timezones():
        if "/" in zone and not zone.startswith(("Etc/", "SystemV/", "US/", "Canada/")):
            cities.setdefault(zone.rsplit("/", 1)[-1].replace("_", " ").lower(), zone)
    return cities


def timezone_for_location(location: Optional[str]) -> Optional[str]:
    parts = [p.strip() for p in (location or "").split(",") if p.strip()]
    if not parts:
        return None
    lowered = [p.lower() for p in parts]
    in_north_america = bool(NORTH_AMERICA & set(lowered))
    for part in parts[1:] or parts:
        zone = _region_zones().get(part.lower())
        if zone and (part.upper() not in AMBIGUOUS_ABBREVIATIONS or in_north_america):
            return zone
    if lowered[-1] in SINGLE_ZONE_COUNTRIES:
        return SINGLE_ZONE_COUNTRIES[lowered[-1]]
    if any(p in INDIA_PLACES for p in lowered):  # an Indian state or city ("Hyderabad", "Pune, MH")
        return "Asia/Kolkata"
    return _city_zones().get(lowered[0])


# ---------------------------------------------------------------------------------------------------------------
# Where a candidate is (#734): the zone is only quoted when it is known, and the source says how it is known.
# The column default (Asia/Kolkata) is not knowledge: a Canadian with no location was emailed in IST and asked
# for Aadhaar.
LOCATION, RESUME, LINKEDIN, PHONE, CANDIDATE, PERSON = "location", "resume", "linkedin", "phone", "candidate", "person"
KNOWN_SOURCES = (LOCATION, RESUME, LINKEDIN, PHONE, CANDIDATE, PERSON)
INDIA_PLACES = {
    "india", "andhra pradesh", "telangana", "karnataka", "tamil nadu", "kerala", "maharashtra", "gujarat",
    "rajasthan", "punjab", "haryana", "delhi", "new delhi", "uttar pradesh", "west bengal", "odisha", "bihar",
    "madhya pradesh", "goa", "hyderabad", "bengaluru", "bangalore", "chennai", "mumbai", "pune", "kolkata", "noida",
    "gurgaon", "gurugram", "ahmedabad", "kochi", "coimbatore", "visakhapatnam", "vijayawada", "jaipur", "chandigarh",
    "indore", "nagpur", "trivandrum", "thiruvananthapuram", "mysore", "mysuru", "warangal", "guntur", "lucknow",
}
ZONE_ALIASES = {"Asia/Calcutta": "Asia/Kolkata"}
MULTI_ZONE_REGIONS = {"US", "CA", "AU", "RU", "BR", "MX", "ID", "KZ", "MN", "CD", "CL", "AR", "ES", "PT", "EC", "NZ",
                      "FR", "GB", "DK", "NL", "UM"}


def _parts(text: Optional[str]):
    return [p.strip().lower() for p in re.split(r"[,/|\n]", text or "") if p.strip()]


def country_for_location(location: Optional[str]) -> Optional[str]:
    """'IN', 'US', 'CA', 'OTHER' (somewhere else named), or None when the location says nothing."""
    parts = _parts(location)
    if not parts:
        return None
    if any(p in INDIA_PLACES for p in parts):
        return "IN"
    if "canada" in parts or any(_region_zones().get(p, "").startswith(("America/Toronto", "America/Vancouver",
                                "America/Edmonton", "America/Winnipeg", "America/Regina", "America/Halifax",
                                "America/Moncton", "America/St_Johns")) and len(p) > 2 for p in parts):
        return "CA"
    if NORTH_AMERICA & set(parts) or any(len(p) > 2 and p in _region_zones() for p in parts):
        return "US"
    return "OTHER" if timezone_for_location(location) else None


def _phone(mobile: Optional[str]):
    import phonenumbers

    raw = (mobile or "").strip()
    if not raw.startswith("+"):
        return None
    try:
        number = phonenumbers.parse(raw, None)
    except phonenumbers.NumberParseException:
        return None
    return number if phonenumbers.region_code_for_number(number) else None


def phone_country(mobile: Optional[str]) -> Optional[str]:
    import phonenumbers

    number = _phone(mobile)
    return phonenumbers.region_code_for_number(number) if number is not None else None


def phone_zone(mobile: Optional[str]) -> Optional[str]:
    """The zone a phone number gives, only for a country with one zone (+91 India); a US or Canadian number could be
    any of several zones, so it gives none."""
    from phonenumbers import timezone as phone_zones

    number = _phone(mobile)
    region = phone_country(mobile)
    if number is None or region in MULTI_ZONE_REGIONS:
        return None
    zones = [z for z in phone_zones.time_zones_for_number(number) if z != "Etc/Unknown"]
    return ZONE_ALIASES.get(zones[0], zones[0]) if len(set(zones)) == 1 else None


def resolve(candidate) -> Tuple[Optional[str], Optional[str]]:
    """(zone, source) from what is on the profile: its location, else the phone where the country has one zone."""
    zone = timezone_for_location(candidate.candidateCurrentLocation)
    if zone:
        return zone, LOCATION
    zone = phone_zone(candidate.candidateMobile)
    if zone:
        return zone, PHONE
    return None, None


def send_zone(candidate) -> str:
    """The zone to time an email's sending by: the known zone; while unknown, the phone country's main zone (a +1
    number is not emailed at 3am because the default says India); else the stored zone."""
    if known(candidate):
        return candidate.timezone
    from phonenumbers import timezone as phone_zones

    mobile = getattr(candidate, "candidateMobile", None)
    number = _phone(mobile)
    zones = [z for z in phone_zones.time_zones_for_number(number) if z != "Etc/Unknown"] if number is not None else []
    if phone_country(mobile) in ("US", "CA"):
        return "America/Toronto" if phone_country(mobile) == "CA" else "America/Chicago"
    return ZONE_ALIASES.get(zones[0], zones[0]) if zones else (candidate.timezone or "Asia/Kolkata")


DEFAULT_ZONE = "Asia/Kolkata"  # the column default: on its own it says nothing about where they are


def known(candidate) -> bool:
    """Where they are is known: a recorded source, or a zone someone set that is not the column default."""
    if getattr(candidate, "timezone_source", None) in KNOWN_SOURCES:
        return True
    zone = getattr(candidate, "timezone", None)
    return bool(zone) and zone != DEFAULT_ZONE


def apply(candidate, source_hint: Optional[str] = None) -> bool:
    """Set the zone and its source from the profile when it can be read. Never overrides what the candidate or one
    of our people set. True when the zone is known after."""
    if getattr(candidate, "timezone_source", None) in (CANDIDATE, PERSON):
        return True
    zone, source = resolve(candidate)
    if zone:
        candidate.timezone, candidate.timezone_source = zone, (source_hint if source == LOCATION and source_hint
                                                               else source)
        return True
    return known(candidate)


def zone_from_text(text: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """(zone, the place) named in a candidate's reply ("I'm in Toronto, Canada", "Dallas TX")."""
    words = re.sub(r"[^a-z ,]", " ", (text or "").lower())
    for line in [l for l in re.split(r"[\n.;!?]", words) if l.strip()][:12]:
        zone = timezone_for_location(line)
        if zone:
            return zone, line.strip()
        tokens = line.split()
        for size in (3, 2, 1):
            for i in range(len(tokens) - size + 1):
                phrase = " ".join(tokens[i:i + size]).strip(" ,")
                if len(phrase) < 4 or phrase in ("time", "there", "here", "work", "home", "date"):
                    continue
                zone = _region_zones().get(phrase) if len(phrase) > 2 else None
                zone = zone or SINGLE_ZONE_COUNTRIES.get(phrase) or _city_zones().get(phrase) or (
                    "Asia/Kolkata" if phrase in INDIA_PLACES else None)
                if zone:
                    return zone, phrase
    return None, None
