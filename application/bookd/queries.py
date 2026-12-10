import random
import threading
import time
import zlib

from datetime import datetime, timezone

from application.bookd import plans, reviews
from application.bookd.goodreads import CatalogIndex
from application.bookd.visibility import available, tag_slug, tags_of
from domain.bookd import languages
from domain.bookd.tiers import (
    TIERS,
    Access,
    cap_period,
    chapter_lock,
    monthly_unlocks,
    narration_lock,
    tier_id,
    unlock_period,
)
from infrastructure.bookd.media import playable_url
from infrastructure.persistence.bookd import (
    get_catalog_store,
    get_progress_store,
    get_review_store,
)
from infrastructure.persistence.bookd_social import get_lend_store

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


# Lookups built from the card list, rebuilt when it is reloaded.
_by_slug_cache: tuple[list[dict] | None, dict[str, dict]] = (None, {})
_index_cache: tuple[list[dict] | None, CatalogIndex | None] = (None, None)


def _books_by_slug() -> dict[str, dict]:
    global _by_slug_cache
    books = _books()
    with _books_lock:
        if _by_slug_cache[0] is not books:
            _by_slug_cache = (books, {b["slug"]: b for b in books})
        return _by_slug_cache[1]


def catalog_index() -> CatalogIndex:
    """The catalog by title, for matching a Goodreads export."""
    global _index_cache
    books = _books()
    with _books_lock:
        if _index_cache[0] is not books or _index_cache[1] is None:
            _index_cache = (books, CatalogIndex([b for b in books if not b.get("disabled")]))
        return _index_cache[1]


_tags_cache: tuple[list[dict] | None, dict[str, tuple[str, list[dict]]]] = (None, {})


def _tag_index() -> dict[str, tuple[str, list[dict]]]:
    """{tag slug: (tag name, its books)} over books that aren't switched off."""
    global _tags_cache
    books = _books()
    with _books_lock:
        if _tags_cache[0] is not books:
            idx: dict[str, tuple[str, list[dict]]] = {}
            for b in books:
                if b.get("disabled"):
                    continue
                for t in tags_of(b):
                    idx.setdefault(tag_slug(t), (t, []))[1].append(b)
            _tags_cache = (books, idx)
        return _tags_cache[1]


def refresh_books() -> None:
    """Reload the card list on the next read: an admin changed a book."""
    global _books_cache
    with _books_lock:
        _books_cache = (0.0, [])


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
    """What the member may open of `book` now: their effective plan (expiry and family counted),
    plus a book unlocked this month or lent to them."""
    if reader is None:
        return Access(tier=None)
    tier = plans.tier_of(reader) or "peach"
    used = reader["unlocks"].get(unlock_period(), [])
    unlocked = book in used
    if not unlocked and TIERS[tier].chapters is not None:
        unlocked = get_lend_store().active_for(
            reader["sub"], book, datetime.now(timezone.utc).isoformat()
        )
    return Access(tier=tier, unlocked=unlocked, unlocks_used=len(used))


def usage_for(reader: dict) -> dict:
    period = unlock_period()
    e = plans.effective(reader)
    tier = e.tier if e else tier_id(reader["tier"])
    allowed = monthly_unlocks(tier)
    year = cap_period()
    return {
        "period": period,
        "unlocks_used": 0 if allowed == 0 else len(reader["unlocks"].get(period, [])),
        "unlocks_allowed": allowed,
        "lends_used": get_lend_store().count_period(reader["sub"], period),
        "lends_allowed": TIERS[tier].lends,
        "books_this_year": len(reader["unlocks"].get(year, [])) if e and e.yearly_cap else None,
        "yearly_cap": e.yearly_cap if e else None,
    }


def own_author(reader: dict) -> dict | None:
    a = reader.get("author")
    if not a:
        return None
    return {
        "enabled": bool(a.get("enabled")),
        "pen_name": a.get("pen_name") or "",
        "bio": a.get("bio", ""),
        "links": a.get("links", []),
        "since": a.get("since"),
    }


def me(
    *, user_id: str, email: str | None, name: str, reader: dict,
    avatar_url: str | None = None, username: str | None = None, is_admin: bool = False,
) -> dict:
    e = plans.effective(reader)
    return {
        "user": {
            "id": user_id,
            "email": email or None,
            "name": name,
            # what they get now: a lapsed plan shows Peach, a family member shows Gold
            "tier": e.tier,
            # what they bought
            "own_tier": e.own_tier,
            "term": e.term,
            "renews_at": reader["renews_at"],
            "expired": e.expired,
            "via_family": e.via_family,
            "avatar_url": avatar_url or None,
            "username": username or None,
            "is_admin": is_admin,
            "adult_confirmed": bool(reader.get("adult_confirmed_at")),
            "profile_public": bool(reader.get("profile_public")),
            "author": own_author(reader),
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
        "tags": tags_of(b),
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


def catalog(reader: dict | None, country: str | None = None) -> dict:
    books = [b for b in _books() if available(b, country)]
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


def search(q: str, country: str | None = None) -> dict:
    # Long enough for any title or author.
    q = q.strip()[:100]
    if not q:
        return {"results": []}
    langs = languages.codes_matching(q)
    found = get_catalog_store().search(q, SEARCH_LIMIT * 2, langs or None)
    return {"results": [card(b) for b in found if available(b, country)][:SEARCH_LIMIT]}


# --- tags ---

TAG_PAGE = 40


def popular_tags(limit: int = 60) -> dict:
    """The tags with the most books, for Search's browse chips."""
    rows = sorted(_tag_index().items(), key=lambda kv: (-len(kv[1][1]), kv[1][0]))[:limit]
    return {"tags": [{"slug": k, "name": name, "count": len(books)} for k, (name, books) in rows]}


def tag_books(slug: str, country: str | None, offset: int, limit: int) -> dict | None:
    hit = _tag_index().get(slug)
    if hit is None:
        return None
    name, books = hit
    shown = [b for b in books if available(b, country)]
    # Books with covers first, then by title.
    shown.sort(key=lambda b: (not b.get("cover_url"), b["title"]))
    page = shown[offset : offset + limit]
    return {
        "slug": slug,
        "name": name,
        "total": len(shown),
        "books": [card(b) for b in page],
        "next_offset": offset + limit if offset + limit < len(shown) else None,
    }


def book_detail(slug: str, reader: dict | None, b: dict | None = None) -> dict | None:
    b = b or get_catalog_store().book(slug)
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
        "rating": get_review_store().summary(slug),
        "rights": b.get("rights"),
        "author_username": b.get("author_username"),
    }


def book_exists(slug: str) -> bool:
    return get_catalog_store().book(slug) is not None


def chapter_count(slug: str) -> int | None:
    b = get_catalog_store().book(slug)
    return None if b is None else b.get("chapter_count", 0)


# --- reviews ---


def book_reviews(slug: str, viewer_sub: str | None, offset: int, limit: int) -> dict:
    """A book's star summary, the viewer's own review, then everyone else's written reviews,
    newest first, a page at a time."""
    store = get_review_store()
    page = store.for_book(slug, offset, limit + 1, exclude_sub=viewer_sub)
    mine = store.get(viewer_sub, slug) if viewer_sub else None
    return {
        "summary": store.summary(slug),
        "mine": reviews.public(mine, viewer_sub) if mine else None,
        "reviews": [reviews.public(d, viewer_sub) for d in page[:limit]],
        "next_offset": offset + limit if len(page) > limit else None,
    }


def card_of(slug: str) -> dict | None:
    b = _books_by_slug().get(slug)
    return card(b) if b else None


def my_reviews(sub: str, offset: int, limit: int) -> dict:
    """Every review and rating the member wrote, newest first, each with its book's card.
    Reviews of books since taken out of the catalog are left out."""
    store = get_review_store()
    page = store.by_sub(sub, offset, limit + 1)
    by_slug = _books_by_slug()
    return {
        "total": store.count_by_sub(sub),
        "reviews": [
            {**reviews.public(d, sub), "book": card(by_slug[d["book"]])}
            for d in page[:limit]
            if d["book"] in by_slug
        ],
        "next_offset": offset + limit if len(page) > limit else None,
    }
