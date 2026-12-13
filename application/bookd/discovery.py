"""What the Library suggests: the genres and languages a member picked, how close each genre is to
the others (the genre web), and how popular each book is, overall and in one country.

The genre web gives every pair of genres a temperature from 0 (unrelated) to 1 (the same genre).
It blends a hand-drawn map of how readers move between genres (BASE_WEB) with how often the
catalog files a book under both (co-occurrence), so it follows the catalog as it grows. When the
rows for the genres a member picked run out of new books, the Library carries on with the genres
warmest to theirs. docs/library-and-discovery.md explains the numbers.

Popularity counts usage events from readers who share usage (reads, book pages opened,
downloads, shares) over POPULAR_DAYS, plus all-time likes. Readers who don't share usage aren't
counted, so with little data the order leans on a small prior (featured, has a cover, has an
audiobook) and a daily shuffle.
"""

import threading
import time
import zlib
from dataclasses import dataclass, field

from domain.bookd import languages as langs
from infrastructure.persistence.bookd_ops import get_event_store
from infrastructure.persistence.bookd_social import get_like_store

# The genres the Library has rows for, in the order they appear with no preferences set.
GENRES = [
    "Classics",
    "Adventure",
    "Romance",
    "Mystery",
    "Horror",
    "Science Fiction",
    "Fantasy",
    "Satire",
    "Short Stories",
    "Poetry",
    "Drama",
    "Myths & Folklore",
    "Children's",
    "Humour",
    "Philosophy",
    "Biography",
    "Travel",
]


def genre_slug(name: str) -> str:
    """"Science Fiction" -> "science-fiction"; "Children's" -> "childrens"; "Myths & Folklore" ->
    "myths-and-folklore". The catalog's genre rows are "genre-" + this."""
    s = name.lower().replace("&", "and").replace("'", "")
    return "-".join(s.split())


GENRE_BY_SLUG = {genre_slug(g): g for g in GENRES}

# --- the genre web ---

# How readers move between genres, 0 to 1, drawn by hand. Symmetric; a missing pair is 0.
BASE_WEB: dict[tuple[str, str], float] = {
    ("Horror", "Mystery"): 0.8,
    ("Horror", "Myths & Folklore"): 0.6,
    ("Horror", "Fantasy"): 0.6,
    ("Horror", "Science Fiction"): 0.55,
    ("Horror", "Short Stories"): 0.5,
    ("Horror", "Classics"): 0.35,
    ("Horror", "Adventure"): 0.3,
    ("Horror", "Drama"): 0.25,
    ("Horror", "Poetry"): 0.2,
    ("Mystery", "Adventure"): 0.55,
    ("Mystery", "Short Stories"): 0.45,
    ("Mystery", "Classics"): 0.4,
    ("Mystery", "Drama"): 0.35,
    ("Mystery", "Science Fiction"): 0.3,
    ("Mystery", "Romance"): 0.25,
    ("Mystery", "Satire"): 0.15,
    ("Science Fiction", "Fantasy"): 0.75,
    ("Science Fiction", "Adventure"): 0.65,
    ("Science Fiction", "Philosophy"): 0.35,
    ("Science Fiction", "Short Stories"): 0.35,
    ("Science Fiction", "Satire"): 0.3,
    ("Science Fiction", "Classics"): 0.3,
    ("Fantasy", "Myths & Folklore"): 0.8,
    ("Fantasy", "Adventure"): 0.65,
    ("Fantasy", "Children's"): 0.5,
    ("Fantasy", "Poetry"): 0.25,
    ("Fantasy", "Romance"): 0.25,
    ("Adventure", "Travel"): 0.6,
    ("Adventure", "Children's"): 0.5,
    ("Adventure", "Classics"): 0.45,
    ("Adventure", "Myths & Folklore"): 0.4,
    ("Adventure", "Romance"): 0.3,
    ("Adventure", "Biography"): 0.25,
    ("Romance", "Drama"): 0.65,
    ("Romance", "Classics"): 0.6,
    ("Romance", "Poetry"): 0.5,
    ("Romance", "Humour"): 0.3,
    ("Romance", "Short Stories"): 0.3,
    ("Classics", "Drama"): 0.55,
    ("Classics", "Poetry"): 0.5,
    ("Classics", "Satire"): 0.45,
    ("Classics", "Philosophy"): 0.4,
    ("Classics", "Short Stories"): 0.4,
    ("Classics", "Biography"): 0.3,
    ("Satire", "Humour"): 0.85,
    ("Satire", "Philosophy"): 0.45,
    ("Satire", "Drama"): 0.4,
    ("Satire", "Short Stories"): 0.35,
    ("Short Stories", "Humour"): 0.4,
    ("Short Stories", "Poetry"): 0.35,
    ("Short Stories", "Children's"): 0.3,
    ("Short Stories", "Drama"): 0.3,
    ("Poetry", "Drama"): 0.5,
    ("Poetry", "Philosophy"): 0.4,
    ("Poetry", "Myths & Folklore"): 0.4,
    ("Drama", "Humour"): 0.35,
    ("Drama", "Philosophy"): 0.3,
    ("Drama", "Biography"): 0.25,
    ("Myths & Folklore", "Children's"): 0.55,
    ("Myths & Folklore", "Travel"): 0.25,
    ("Myths & Folklore", "Philosophy"): 0.25,
    ("Children's", "Humour"): 0.5,
    ("Humour", "Travel"): 0.25,
    ("Philosophy", "Biography"): 0.45,
    ("Biography", "Travel"): 0.55,
}

# Share of a temperature that comes from the hand-drawn web; the rest is catalog co-occurrence.
BASE_SHARE = 0.75


def base_edge(a: str, b: str) -> float:
    if a == b:
        return 1.0
    return BASE_WEB.get((a, b), BASE_WEB.get((b, a), 0.0))


def co_occurrence(books: list[dict]) -> dict[tuple[str, str], float]:
    """Jaccard overlap of each pair of genres over the books filed under them."""
    members: dict[str, set[str]] = {g: set() for g in GENRES}
    for b in books:
        for g in b.get("genres", []):
            if g in members:
                members[g].add(b["slug"])
    out: dict[tuple[str, str], float] = {}
    for i, a in enumerate(GENRES):
        for c in GENRES[i + 1 :]:
            union = len(members[a] | members[c])
            if union:
                j = len(members[a] & members[c]) / union
                if j:
                    out[(a, c)] = out[(c, a)] = j
    return out


@dataclass
class GenreWeb:
    """Temperatures between every pair of genres, for one version of the catalog."""

    co: dict[tuple[str, str], float] = field(default_factory=dict)

    def temperature(self, a: str, b: str) -> float:
        if a == b:
            return 1.0
        # Co-occurrence is small (a few books in common), so it's scaled up before blending.
        co = min(1.0, self.co.get((a, b), 0.0) * 4)
        return round(BASE_SHARE * base_edge(a, b) + (1 - BASE_SHARE) * co, 4)

    def warmth(self, genre: str, picked: list[str]) -> float:
        """How close `genre` is to the picked genres: its warmest link, plus a little for each other."""
        if not picked:
            return 0.0
        temps = [self.temperature(p, genre) for p in picked]
        return max(temps) + 0.15 * sum(temps) / len(temps)

    def after(self, picked: list[str], order: list[str] | None = None) -> list[tuple[str, float]]:
        """Every genre not picked, warmest to the picked ones first. Ties keep `order`
        (GENRES by default)."""
        order = order or GENRES
        rest = [g for g in order if g not in picked]
        return sorted(((g, self.warmth(g, picked)) for g in rest), key=lambda gw: -gw[1])


_web_lock = threading.Lock()
_web_cache: tuple[int, GenreWeb] | None = None


def genre_web(books: list[dict]) -> GenreWeb:
    """The web for this catalog; rebuilt when the card list changes."""
    global _web_cache
    key = id(books)
    with _web_lock:
        if _web_cache is None or _web_cache[0] != key:
            _web_cache = (key, GenreWeb(co_occurrence(books)))
        return _web_cache[1]


# --- what a member picked ---

GENRES_MAX = len(GENRES)
LANGUAGES_MAX = 10
PINNED_MAX = 10
DEFAULT_LANGUAGES = ["en"]


@dataclass(frozen=True)
class Taste:
    """Genre names in the order picked, language codes, and the row ids pinned to the top."""

    genres: tuple[str, ...] = ()
    languages: tuple[str, ...] = tuple(DEFAULT_LANGUAGES)
    pinned: tuple[str, ...] = ()


def _row_id_ok(r: str) -> bool:
    return 0 < len(r) <= 60 and all(ch.isalnum() or ch == "-" for ch in r)


def clean(genres: list[str] | None, languages: list[str] | None, pinned: list[str] | None) -> Taste:
    """Keeps known genre slugs (as names) and language codes, and well-formed row ids, each once."""
    g: list[str] = []
    for s in genres or []:
        name = GENRE_BY_SLUG.get(s.strip().lower())
        if name and name not in g:
            g.append(name)
    lang: list[str] = []
    for c in languages or []:
        c = c.strip().lower()
        if c in langs.LANGUAGES and c not in lang:
            lang.append(c)
    pins: list[str] = []
    for r in pinned or []:
        r = r.strip().lower()
        if _row_id_ok(r) and r not in pins:
            pins.append(r)
    return Taste(tuple(g[:GENRES_MAX]), tuple(lang[:LANGUAGES_MAX]) or tuple(DEFAULT_LANGUAGES), tuple(pins[:PINNED_MAX]))


def taste_doc(t: Taste, set_at: str | None = None) -> dict:
    return {
        "genres": [genre_slug(g) for g in t.genres],
        "languages": list(t.languages),
        "pinned": list(t.pinned),
        "set_at": set_at,
    }


# --- popularity ---

POPULAR_DAYS = 30
# A country needs this many counted events before the Library calls a row "Popular in <country>".
COUNTRY_MIN_EVENTS = 20
_WEIGHTS = {"read": 3, "book_view": 1, "download": 2, "share": 2}
LIKE_WEIGHT = 4
_POP_TTL = 600
_pop_lock = threading.Lock()
_pop_cache: dict[str | None, tuple[float, dict[str, float], int]] = {}


def popularity(country: str | None = None) -> tuple[dict[str, float], int]:
    """({slug: score}, events counted). Without a country, everywhere, likes included; with one,
    only events from that country. Cached for ten minutes."""
    now = time.monotonic()
    with _pop_lock:
        hit = _pop_cache.get(country)
        if hit and now - hit[0] < _POP_TTL:
            return hit[1], hit[2]
    counts = get_event_store().book_counts(POPULAR_DAYS, list(_WEIGHTS), country)
    scores: dict[str, float] = {}
    events = 0
    for slug, per in counts.items():
        for t, n in per.items():
            scores[slug] = scores.get(slug, 0.0) + _WEIGHTS.get(t, 0) * n
            events += n
    if country is None:
        for slug, n in get_like_store().like_counts("book").items():
            scores[slug] = scores.get(slug, 0.0) + LIKE_WEIGHT * n
    with _pop_lock:
        _pop_cache[country] = (now, scores, events)
    return scores, events


def forget_popularity() -> None:
    with _pop_lock:
        _pop_cache.clear()


def prior(b: dict) -> float:
    """Below any real count: orders books nobody has read yet."""
    return 0.5 * bool(b.get("featured")) + 0.3 * bool(b.get("cover_url")) + 0.15 * bool(b.get("has_narration"))


def ranked(books: list[dict], scores: dict[str, float], key: str, day: int) -> list[dict]:
    """Most popular first; books level on score in a daily order of their own (per row)."""
    salt = zlib.crc32(f"{day}:{key}".encode())
    return sorted(
        books,
        key=lambda b: (-(scores.get(b["slug"], 0.0) + prior(b)), zlib.crc32(b["slug"].encode()) ^ salt),
    )


# Common countries' names for row titles; a country missing here gets "Popular near you".
COUNTRY_NAMES = {
    "IN": "India", "US": "the United States", "GB": "the United Kingdom", "CA": "Canada",
    "AU": "Australia", "NZ": "New Zealand", "IE": "Ireland", "ZA": "South Africa", "NG": "Nigeria",
    "KE": "Kenya", "GH": "Ghana", "EG": "Egypt", "PK": "Pakistan", "BD": "Bangladesh", "LK": "Sri Lanka",
    "NP": "Nepal", "BT": "Bhutan", "MV": "the Maldives", "AE": "the UAE", "SA": "Saudi Arabia",
    "QA": "Qatar", "KW": "Kuwait", "OM": "Oman", "BH": "Bahrain", "SG": "Singapore", "MY": "Malaysia",
    "ID": "Indonesia", "PH": "the Philippines", "TH": "Thailand", "VN": "Vietnam", "JP": "Japan",
    "KR": "South Korea", "CN": "China", "HK": "Hong Kong", "TW": "Taiwan", "FR": "France",
    "DE": "Germany", "ES": "Spain", "IT": "Italy", "PT": "Portugal", "NL": "the Netherlands",
    "BE": "Belgium", "CH": "Switzerland", "AT": "Austria", "SE": "Sweden", "NO": "Norway",
    "DK": "Denmark", "FI": "Finland", "PL": "Poland", "GR": "Greece", "TR": "Türkiye", "RU": "Russia",
    "UA": "Ukraine", "IL": "Israel", "IR": "Iran", "BR": "Brazil", "MX": "Mexico", "AR": "Argentina",
    "CL": "Chile", "CO": "Colombia", "PE": "Peru",
}


def country_title(code: str) -> str:
    name = COUNTRY_NAMES.get(code)
    return f"Popular in {name}" if name else "Popular near you"
