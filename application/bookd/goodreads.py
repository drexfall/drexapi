"""Goodreads library export onto bookd.

Goodreads' export (My Books > Import and export > Export Library) is a CSV with a row per book:
Title, Author, My Rating (0 = not rated), My Review (HTML), Spoiler, Exclusive Shelf (read,
currently-reading, to-read), Bookshelves (custom shelves, comma-separated), Date Read, Date Added...

Goodreads has no id bookd knows, and bookd has no ISBNs, so rows are matched to the catalog by
title and author surname. Rows whose book isn't in the catalog are reported and left out.

What a matched row becomes:
- a rating and/or review: a bookd review (kept when the member already reviewed the book,
  unless they ask to overwrite)
- a shelf the member picked: the book is added to their Library, which spends this month's books
  (currently-reading first, then read, then the rest, each in file order) until none are left;
  the dry run lists which fit and which don't
- currently-reading: the book also shows under Reading now, from chapter 1, unless they've
  already started it here
"""

import csv
import io
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from html import unescape

REQUIRED_COLUMNS = {"Title", "Author", "My Rating", "Exclusive Shelf"}
MAX_ROWS = 50_000
# The report lists this many of each; the counts cover every row.
REPORT_MATCHED = 1_000
REPORT_UNMATCHED = 300

READING_SHELF = "currently-reading"

csv.field_size_limit(10_000_000)


class NotGoodreads(ValueError):
    """The file isn't a Goodreads library export."""


@dataclass
class Row:
    title: str
    author: str
    rating: int | None
    review: str
    spoiler: bool
    shelf: str
    shelves: list[str]
    # ISO timestamp: when it was read, else when it was shelved
    date: str | None


@dataclass
class Match:
    slug: str
    book: dict
    row: Row
    # every shelf any row for this book was on
    shelves: set[str] = field(default_factory=set)
    # where the book's first row sits in the file
    order: int = 0


# --- reading the CSV ---


def _date(value: str | None) -> str | None:
    """Goodreads writes 2019/05/12."""
    m = re.fullmatch(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", (value or "").strip())
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return None
    return f"{y:04d}-{mo:02d}-{d:02d}T00:00:00+00:00"


def review_text(html: str) -> str:
    """Goodreads reviews are HTML: <br/> for line breaks, a few inline tags."""
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.I)
    text = re.sub(r"</p\s*>|<p(\s[^>]*)?>", "\n\n", text, flags=re.I)
    return unescape(re.sub(r"<[^>]+>", "", text)).strip()


def parse(text: str) -> list[Row]:
    """Rows of a Goodreads export. Raises NotGoodreads when the columns aren't Goodreads'."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    columns = {c.strip() for c in reader.fieldnames or []}
    if not REQUIRED_COLUMNS <= columns:
        raise NotGoodreads(
            "That file isn't a Goodreads export. On Goodreads, open My Books, then Import and "
            "export, then Export Library, and pick the CSV it makes."
        )
    rows: list[Row] = []
    try:
        for i, raw in enumerate(reader):
            if i >= MAX_ROWS:
                break
            r = {(k or "").strip(): (v or "").strip() for k, v in raw.items() if isinstance(v, str)}
            title = r.get("Title", "")
            if not title:
                continue
            try:
                rating = int(float(r.get("My Rating") or 0))
            except ValueError:
                rating = 0
            shelf = r.get("Exclusive Shelf", "").lower()
            shelves = [s.strip().lower() for s in r.get("Bookshelves", "").split(",") if s.strip()]
            rows.append(Row(
                title=title,
                author=r.get("Author", ""),
                rating=rating if 1 <= rating <= 5 else None,
                review=review_text(r.get("My Review", "")),
                spoiler=r.get("Spoiler", "").lower() == "true",
                shelf=shelf,
                shelves=list(dict.fromkeys([s for s in [shelf, *shelves] if s])),
                date=_date(r.get("Date Read")) or _date(r.get("Date Added")),
            ))
    except csv.Error as exc:
        raise NotGoodreads(f"That CSV couldn't be read ({exc}). Export it from Goodreads again.")
    return rows


# --- matching rows to the catalog ---

_ARTICLE = re.compile(r"^(the|a|an)\s+")
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "phd", "md"}


def _fold(s: str) -> str:
    """Lowercase ASCII: "Brontë" and "Bronte" compare equal."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return s.lower().replace("&", " and ")


def _key(s: str) -> str:
    s = " ".join(re.sub(r"[^a-z0-9 ]+", " ", s).split())
    return _ARTICLE.sub("", s)


def title_keys(title: str) -> list[str]:
    """The whole title, then the title without its subtitle: "Frankenstein; or, The Modern
    Prometheus" and "Frankenstein: The 1818 Text" both reach "frankenstein". Series notes in
    brackets ("(Sherlock Holmes, #3)") are dropped."""
    t = re.sub(r"\s*[(\[][^)\]]*[)\]]", " ", _fold(title))
    full = _key(t)
    short = _key(re.split(r"[:;]|,\s+or\s|\s+or,\s", t)[0])
    return [k for k in dict.fromkeys([full, short]) if k]


def _surname(name: str) -> str:
    tokens = [t for t in _key(_fold(name)).split() if t not in _SUFFIXES]
    return tokens[-1] if tokens else ""


def _author_tokens(name: str) -> set[str]:
    return set(_key(_fold(name)).split()) - _SUFFIXES


def same_author(goodreads: str, catalog: str) -> bool:
    """Goodreads' author's surname is one of the catalog author's names, or nearly
    (Dostoevsky / Dostoyevsky)."""
    surname = _surname(goodreads)
    if not surname:
        return False
    tokens = _author_tokens(catalog)
    if surname in tokens:
        return True
    return len(surname) > 3 and any(
        len(t) > 3 and SequenceMatcher(None, surname, t).ratio() >= 0.8 for t in tokens
    )


class CatalogIndex:
    """The catalog's books by title key, built once per catalog load."""

    def __init__(self, books: list[dict]) -> None:
        self._by_key: dict[str, list[dict]] = {}
        for b in books:
            for k in title_keys(b["title"]):
                self._by_key.setdefault(k, []).append(b)

    def find(self, title: str, author: str) -> dict | None:
        for k in title_keys(title):
            hits = [b for b in self._by_key.get(k, []) if same_author(author, b.get("author", ""))]
            if hits:
                surname = _surname(author)
                # English before translations; the author spelled as Goodreads spells them; then
                # an edition with a cover, Standard Ebooks' before others.
                return min(hits, key=lambda b: (
                    (b.get("language") or "en") != "en",
                    surname not in _author_tokens(b.get("author", "")),
                    not b.get("cover_url"),
                    b.get("source") != "standardebooks",
                ))
        return None


def _better(a: Row, b: Row) -> Row:
    """Of two rows for one book (two editions), the one with more to import."""
    rank = lambda r: (bool(r.review), r.rating is not None, r.date or "")  # noqa: E731
    return a if rank(a) >= rank(b) else b


@dataclass
class Plan:
    rows: list[Row]
    matches: list[Match]
    unmatched: list[Row]

    def report(self, card) -> dict:
        """What the import would do (or did): `card` turns a catalog book into a BookCard."""
        shelves: dict[str, dict] = {}
        for r in self.rows:
            for s in r.shelves:
                shelves.setdefault(s, {"name": s, "rows": 0, "matched": 0})["rows"] += 1
        for m in self.matches:
            for s in m.shelves:
                shelves[s]["matched"] += 1
        order = {"to-read": 0, READING_SHELF: 1, "read": 2}
        return {
            "rows": len(self.rows),
            "matched_count": len(self.matches),
            "unmatched_count": len(self.unmatched),
            "ratings": sum(1 for m in self.matches if m.row.rating is not None),
            "reviews": sum(1 for m in self.matches if m.row.review),
            "shelves": sorted(shelves.values(), key=lambda s: (order.get(s["name"], 3), -s["rows"], s["name"])),
            "matched": [match_doc(m, card) for m in self.matches[:REPORT_MATCHED]],
            "unmatched": [
                {"title": r.title, "author": r.author, "shelf": r.shelf}
                for r in self.unmatched[:REPORT_UNMATCHED]
            ],
            # the shelved books that fit in this month's books, and the ones that don't (see split_adds)
            "fits": [],
            "over": [],
            "applied": None,
        }


def match_doc(m: Match, card) -> dict:
    """A matched book as the report lists it (GoodreadsMatch)."""
    return {
        "book": card(m.book),
        "goodreads_title": m.row.title,
        "rating": None if m.row.rating is None else m.row.rating * 20,
        "has_review": bool(m.row.review),
        "shelves": sorted(m.shelves),
    }


def plan(rows: list[Row], index: CatalogIndex, allow=None) -> Plan:
    """`allow(book)`: False for books this reader can't open (switched off, or not in their country)."""
    by_slug: dict[str, Match] = {}
    unmatched: list[Row] = []
    for i, r in enumerate(rows):
        book = index.find(r.title, r.author)
        if book is None or (allow is not None and not allow(book)):
            unmatched.append(r)
            continue
        m = by_slug.get(book["slug"])
        if m is None:
            by_slug[book["slug"]] = Match(slug=book["slug"], book=book, row=r, shelves=set(r.shelves), order=i)
        else:
            m.row = _better(m.row, r)
            m.shelves |= set(r.shelves)
    matches = sorted(by_slug.values(), key=lambda m: m.book["title"])
    return Plan(rows=rows, matches=matches, unmatched=unmatched)


# --- spending the month's books ---

_ADD_FIRST = {READING_SHELF: 0, "read": 1}


def adds_order(matches: list[Match], shelves: set[str]) -> list[Match]:
    """The matches on `shelves`, in the order an import adds them: currently-reading, then read,
    then the rest, each in file order."""
    shelved = [m for m in matches if m.shelves & shelves]
    return sorted(shelved, key=lambda m: (min(_ADD_FIRST.get(s, 2) for s in m.shelves & shelves), m.order))


def split_adds(
    ordered: list[Match],
    in_library: Callable[[str], bool],
    free: Callable[[str], bool],
    left: int | None,
    blocked: bool = False,
) -> tuple[list[Match], list[Match]]:
    """(fits, over): books already in the library, or added earlier this month, cost nothing and fit;
    the others fit while `left` (None = unlimited) lasts. `blocked`, a child whose adds wait for
    approval, adds nothing, so only books already in the library fit."""
    fits: list[Match] = []
    over: list[Match] = []
    for m in ordered:
        if in_library(m.slug):
            fits.append(m)
        elif blocked:
            over.append(m)
        elif free(m.slug):
            fits.append(m)
        elif left is None:
            fits.append(m)
        elif left > 0:
            fits.append(m)
            left -= 1
        else:
            over.append(m)
    return fits, over
