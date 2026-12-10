"""Which catalog books a reader can see: admins can switch a book off, or limit it by country.

A country rule is {"mode": "block" | "allow", "countries": ["IN", ...]} (ISO 3166 alpha-2):
block hides the book in those countries, allow shows it only there. The reader's country comes
from a request header (Cloudflare's CF-IPCountry; see Settings.bookd_country_header).
"""

import re
import unicodedata

from infrastructure.config import get_settings

# Cloudflare's codes for "unknown" and "Tor".
_NO_COUNTRY = {"XX", "T1"}


def country_from(header_value: str | None) -> str | None:
    c = (header_value or "").strip().upper()
    return c if len(c) == 2 and c.isalpha() and c not in _NO_COUNTRY else None


def geo_allows(book: dict, country: str | None) -> bool:
    rule = book.get("geo") or {}
    countries = {c.upper() for c in rule.get("countries") or []}
    if not countries:
        return True
    if country is None:
        return get_settings().bookd_unknown_country_allowed
    if rule.get("mode") == "allow":
        return country in countries
    return country not in countries


def available(book: dict, country: str | None) -> bool:
    """Shown in rows and search, and openable."""
    return not book.get("disabled") and geo_allows(book, country)


# --- tags ---

MAX_TAGS = 12


def tags_of(book: dict) -> list[str]:
    """A book's tags; its genres until tags_build (or an admin) has given it some."""
    return list(book.get("tags") or book.get("genres") or [])


def tag_slug(name: str) -> str:
    """"Science Fiction" -> "science-fiction"; "Children's" -> "childrens"."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ").replace("'", "")
    return "-".join(re.findall(r"[a-z0-9]+", s))


def clean_tags(tags: list[str]) -> list[str]:
    """Trimmed, de-duplicated (ignoring case), at most MAX_TAGS, each 1-40 characters."""
    out: dict[str, str] = {}
    for t in tags:
        t = " ".join(str(t).split())[:40]
        if t and tag_slug(t) and tag_slug(t) not in out:
            out[tag_slug(t)] = t
    return list(out.values())[:MAX_TAGS]
