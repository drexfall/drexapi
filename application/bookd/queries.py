import random
import threading
import time
import zlib

from domain.bookd import languages
from domain.bookd.tiers import (
    Access,
    chapter_lock,
    monthly_unlocks,
    narration_lock,
    tier_id,
    unlock_period,
)
from infrastructure.bookd.media import playable_url
from infrastructure.persistence.bookd import get_catalog_store, get_progress_store

GENRE_ROWS = [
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
SEARCH_LIMIT = 50
CONTINUE_LIMIT = 20
# A home row shows this many books; a bigger shelf shows a different selection each day.
ROW_LIMIT = 40
# The card list is read on every home-screen load; the catalog changes only when the importer runs.
_BOOKS_TTL = 300
_books_cache: tuple[float, list[dict]] = (0.0, [])
_books_lock = threading.Lock()


def _books() -> list[dict]:
    global _books_cache
    with _books_lock:
        at, books = _books_cache
        if time.monotonic() - at > _BOOKS_TTL or not books:
            books = get_catalog_store().books()
            _books_cache = (time.monotonic(), books)
        return books


def _row_id(kind: str, name: str) -> str:
    """"Science Fiction" -> "genre-science-fiction"; "Children's" -> "genre-childrens"."""
    slug = name.lower().replace("&", "and").replace("'", "")
    return f"{kind}-{'-'.join(slug.split())}"


def _shelf(books: list[dict], key: str, day: int) -> list[dict]:
    """Up to ROW_LIMIT books: all of a small shelf, a daily-rotating pick of a big one."""
    if len(books) <= ROW_LIMIT:
        return books
    pick = random.Random(day * 1_000_003 + zlib.crc32(key.encode())).sample(books, ROW_LIMIT)
    # Books with cover art lead the row.
    return sorted(pick, key=lambda b: not b.get("cover_url"))


def access_for(reader: dict | None, book: str) -> Access:
    if reader is None:
        return Access(tier=None)
    # Read models written before Peach / Navy / Gold may hold old tier ids.
    tier = tier_id(reader["tier"])
    used = reader["unlocks"].get(unlock_period(), [])
    return Access(tier=tier, unlocked=book in used, unlocks_used=len(used))


def usage_for(reader: dict) -> dict:
    period = unlock_period()
    allowed = monthly_unlocks(reader["tier"])
    return {
        "period": period,
        "unlocks_used": 0 if allowed == 0 else len(reader["unlocks"].get(period, [])),
        "unlocks_allowed": allowed,
    }


def me(
    *, user_id: str, email: str | None, name: str, reader: dict,
    avatar_url: str | None = None, username: str | None = None,
) -> dict:
    return {
        "user": {
            "id": user_id,
            "email": email or None,
            "name": name,
            "tier": tier_id(reader["tier"]),
            "renews_at": reader["renews_at"],
            "avatar_url": avatar_url or None,
            "username": username or None,
        },
        "usage": usage_for(reader),
    }


def card(b: dict) -> dict:
    return {
        "slug": b["slug"],
        "title": b["title"],
        "author": b["author"],
        "cover_url": b.get("cover_url"),
        "year": b.get("year"),
        "genres": b.get("genres", []),
        "has_narration": bool(b.get("has_narration")),
        "language": b.get("language") or "en",
    }


def progress_doc(p: dict, chapter_count: int) -> dict:
    percent = (
        min(100, int(p["chapter_idx"] / chapter_count * 100 + 0.5))
        if chapter_count > 0
        else 0
    )
    return {
        "chapter_idx": p["chapter_idx"],
        "paragraph": p["paragraph"],
        "percent": percent,
        "updated_at": p["updated_at"],
    }


def catalog(reader: dict | None) -> dict:
    books = _books()
    by_slug = {b["slug"]: b for b in books}
    featured = [b for b in books if b.get("featured")]
    # Same hero all day, a different one tomorrow.
    day = int(time.time() // 86_400)
    hero = featured[day % len(featured)] if featured else (books[0] if books else None)
    hero_doc = (get_catalog_store().book(hero["slug"]) or hero) if hero else None

    rows: list[dict] = []
    continue_reading: list[dict] = []
    if reader is not None:
        for p in get_progress_store().recent(reader["sub"], CONTINUE_LIMIT):
            b = by_slug.get(p["book"])
            if b:
                continue_reading.append(
                    {**card(b), "progress": progress_doc(p, b.get("chapter_count", 0))}
                )
        mine = [
            card(by_slug[i["book"]]) for i in reader["my_list"] if i["book"] in by_slug
        ]
        if mine:
            rows.append({"id": "my-list", "title": "Library", "books": mine})

    def shelf(row_id: str, title: str, picked: list[dict]) -> None:
        if picked:
            rows.append({"id": row_id, "title": title, "books": [card(b) for b in _shelf(picked, row_id, day)]})

    shelf("start-here", "Where to start", featured)
    shelf("narrated", "With audiobooks", [b for b in books if b.get("has_narration")])

    by_lang: dict[str, list[dict]] = {}
    for b in books:
        by_lang.setdefault(b.get("language") or "en", []).append(b)
    many_languages = len(by_lang) > 1

    def language_rows(codes) -> None:
        for code in codes:
            if code in by_lang and code != "en":
                en, own = languages.LANGUAGES.get(code, (code, code))
                shelf(f"lang-{code}", en if own == en else f"{en} · {own}", by_lang[code])

    # Indian languages before genres, the rest of the world after.
    language_rows(c for c in languages.LANGUAGES if c in languages.INDIAN)
    for genre in GENRE_ROWS:
        # With many languages, genre rows stay in English so a row reads as one shelf.
        pool = by_lang.get("en", []) if many_languages else books
        shelf(_row_id("genre", genre), genre, [b for b in pool if genre in b.get("genres", [])])
    language_rows([c for c in languages.LANGUAGES if c not in languages.INDIAN]
                  + sorted(c for c in by_lang if c not in languages.LANGUAGES))

    return {
        "hero": (
            {**card(hero_doc), "description": hero_doc.get("description", "")} if hero_doc else None
        ),
        "continue_reading": continue_reading,
        "rows": rows,
    }


def search(q: str) -> dict:
    # Long enough for any title or author.
    q = q.strip()[:100]
    if not q:
        return {"results": []}
    langs = languages.codes_matching(q)
    return {"results": [card(b) for b in get_catalog_store().search(q, SEARCH_LIMIT, langs or None)]}


def book_detail(slug: str, reader: dict | None) -> dict | None:
    try:
        b = get_catalog_store().book(slug)
    except Exception as e:
        return e
    if not b:
        return None
    access = access_for(reader, slug)
    n_lock = narration_lock(access.tier)
    prog = get_progress_store().get(reader["sub"], slug) if reader else None
    return {
        **card(b),
        "description": b.get("description", ""),
        "chapters": [
            {**c, "locked": chapter_lock(access, c["idx"])}
            for c in b.get("chapters", [])
        ],
        "narration": {
            "locked": n_lock,
            # Signed per request, so a URL only works for a few hours and only reaches people who can listen.
            "tracks": [
                {
                    "idx": t["idx"],
                    "title": t["title"],
                    "url": playable_url(t["url"]) if n_lock is None else None,
                    "duration_sec": t.get("duration_sec"),
                }
                for t in b.get("tracks", [])
            ],
        },
        "in_my_list": bool(reader)
        and any(i["book"] == slug for i in reader["my_list"]),
        "unlocked": access.unlocked,
        "progress": progress_doc(prog, b.get("chapter_count", 0)) if prog else None,
    }


def book_exists(slug: str) -> bool:
    return get_catalog_store().book(slug) is not None


def chapter_count(slug: str) -> int | None:
    b = get_catalog_store().book(slug)
    return None if b is None else b.get("chapter_count", 0)
