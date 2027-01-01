import threading
import time

from dataclasses import dataclass
from datetime import datetime, timezone

from application.bookd import discovery, plans, reviews
from application.bookd.discovery import Taste
from application.bookd.goodreads import CatalogIndex
from application.bookd.visibility import available, geo_allows, tag_slug, tags_of
from domain.bookd import languages
from domain.bookd.tiers import (
    PREVIEW_CHAPTERS,
    duo_of,
    LockReason,
    TierId,
    add_period,
    period_resets_on,
)
from infrastructure.bookd.media import playable_url
from infrastructure.persistence.bookd import (
    get_catalog_store,
    get_progress_store,
    get_review_store,
)
from infrastructure.persistence.bookd_social import get_flag_store, get_lend_store, get_like_store

# The genres with Library rows (discovery.GENRES); studio.py reads them from here too.
GENRE_ROWS = discovery.GENRES
SEARCH_LIMIT = 50
CONTINUE_LIMIT = 20
# A home row holds this many books; a bigger shelf shows a different selection each day.
ROW_LIMIT = 40
# Home is sent a few rows at a time and each row a few books at a time (the app asks for more as
# the reader scrolls down or along a row). These are the most one request may ask for.
CATALOG_ROWS_MAX = 50
ROW_PAGE_MAX = ROW_LIMIT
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


@dataclass(frozen=True)
class Access:
    """What a member may open of one book now."""

    # their effective tier; None when signed out
    tier: TierId | None
    in_library: bool
    # the member wrote this book (studio.owner_of)
    owner: bool
    # an active claimed lend
    lent: bool
    # books still to add this month (a Duo's or Family's, shared); None = unlimited
    adds_left: int | None
    # 0 when the book is in adds[this month] or was bought for them, else 1
    add_cost: int
    # "needed" | "pending" | "off" | None (sharing.approval_for)
    approval: str | None
    # someone in the member's Duo or Family shares this book with them (sharing.shared_by)
    shared: bool = False


_GUEST = Access(tier=None, in_library=False, owner=False, lent=False, adds_left=None, add_cost=1, approval=None)


def chapter_lock(access: Access, idx: int) -> LockReason | None:
    """None when chapter `idx` opens, else why it doesn't. Narration track `idx` follows the same rule."""
    if idx < PREVIEW_CHAPTERS:
        return None
    if access.tier is None:
        return "sign_in"
    if access.in_library or access.owner or access.lent or access.shared:
        return None
    if access.add_cost == 0 or access.approval is not None:
        return "unlock"
    return "limit_reached" if access.adds_left is not None and access.adds_left <= 0 else "unlock"


def adds_this_month(reader: dict, period: str | None = None) -> list[str]:
    """Books the member added in `period` (this month by default). Docs from before plans v2 have none."""
    return (reader.get("adds") or {}).get(period or add_period(), [])


def bought(reader: dict) -> list[str]:
    """Books someone paid for in the Marketplace, for this member to keep."""
    return reader.get("bought") or []


def keeps(reader: dict | None, b: dict) -> bool:
    """Whether the member can still open a book its author took out of the catalog: they bought it. The
    studio marks such a book `kept`. One an admin switched off isn't, and nobody opens it."""
    return bool(b.get("kept")) and reader is not None and b["slug"] in bought(reader)


def _own_books(reader: dict, books: list[dict], country: str | None) -> dict[str, dict]:
    """{slug: book} for a member's own rows: `books`, and the ones they keep (keeps)."""
    out = {b["slug"]: b for b in books}
    for slug in bought(reader):
        b = _books_by_slug().get(slug)
        if b and keeps(reader, b) and geo_allows(b, country):
            out[slug] = b
    return out


def in_library(reader: dict | None, book: str) -> bool:
    return bool(reader) and any(i["book"] == book for i in reader["my_list"])


def access_for(reader: dict | None, book: str, e: plans.Effective | None = None) -> Access:
    """What the member may open of `book` now: anything in their library, their own books and active
    lends; past the preview, anything else waits on an add. `e` is the member's effective plan, when
    the caller has it already."""
    if reader is None:
        return _GUEST
    # Imported here: studio and sharing import this module.
    from application.bookd import sharing, studio

    e = e or plans.effective(reader)
    sub = reader["sub"]
    used = adds_this_month(reader)
    mine = in_library(reader, book)
    owner = not mine and studio.owner_of(book) == sub
    lent = not (mine or owner) and get_lend_store().active_for(
        sub, book, datetime.now(timezone.utc).isoformat()
    )
    shared = not (mine or owner or lent) and sharing.shared_by(sub, book) is not None
    return Access(
        tier=e.tier,
        in_library=mine,
        owner=owner,
        lent=lent,
        adds_left=e.left(len(used)),
        add_cost=0 if book in used or book in bought(reader) else 1,
        # Nothing to approve for a book they have, wrote or get shared.
        approval=None if (mine or owner or shared) else sharing.approval_for(sub, book, reader, e),
        shared=shared,
    )


# Old app builds show unlocksAllowed in their copy and read null as 0; this stands for unlimited.
UNLIMITED_FOR_OLD_BUILDS = 9999


def usage_for(reader: dict, e: plans.Effective | None = None) -> dict:
    """Books added this month against the plan's allowance, plus the old unlock and lend fields,
    filled for app builds still in the stores. In a Duo or Family the allowance is the group's, and
    pool_used counts what everyone in it added."""
    e = e or plans.effective(reader)
    period = add_period()
    used = len(adds_this_month(reader, period))
    allowed = e.adds
    pool_used = used + e.others_used
    return {
        "period": period,
        "adds_used": used,
        "adds_allowed": allowed,
        "pooled": e.pooled,
        "pool_used": pool_used,
        "resets_on": period_resets_on(period),
        # Old builds show allowed less used, so they get the group's count.
        "unlocks_used": pool_used,
        "unlocks_allowed": UNLIMITED_FOR_OLD_BUILDS if allowed is None else allowed,
        # Lending has ended.
        "lends_used": 0,
        "lends_allowed": 0,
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
    # Imported here: sharing imports this module.
    from application.bookd import sharing

    e = plans.effective(reader)
    state = sharing.member_state(reader["sub"], e)
    share = reader.get("share_reading")
    return {
        "user": {
            "id": user_id,
            "email": email or None,
            "name": name,
            # what they get now: a lapsed plan shows Casual, a group member the Duo's or Family's plan
            "tier": e.tier,
            # what they bought
            "own_tier": e.own_tier,
            "family": e.family,
            # their own plan is a Duo (follows from own_tier; kept for older builds)
            "duo": duo_of(reader),
            "term": reader.get("term"),
            "renews_at": reader.get("renews_at"),
            "auto_renew": bool(reader.get("auto_renew")),
            "expired": e.expired,
            "via_family": e.via_family,
            "avatar_url": avatar_url or None,
            "username": username or None,
            "is_admin": is_admin,
            "adult_confirmed": bool(reader.get("adult_confirmed_at")),
            "profile_public": bool(reader.get("profile_public")),
            "author": own_author(reader),
            # None until the app has asked them
            "share_reading": None if share is None else bool(share),
            "family_role": state["role"],
            "family_rank": state["rank"],
            "book_rule": state["books"],
            "child": bool(state["child"]),
            # only for a child
            "controls": state["controls"] if state["child"] else None,
        },
        "usage": usage_for(reader, e),
    }


# Every card asks for this switch, so it is read from the store at most this often. Flipping it here
# (set_narration) shows at once.
_NARRATION_TTL = 30
_narration_cache: tuple[float, bool] | None = None


def narration_enabled() -> bool:
    """The admins' switch for recorded audiobooks (PUT /admin/settings). Off, the default: no book
    says it has one, no track or its URL is sent, and the Library has no "With audiobooks" row. The
    recordings stay stored. Read-aloud in the reader's own voice isn't part of it."""
    global _narration_cache
    if _narration_cache is None or time.monotonic() - _narration_cache[0] > _NARRATION_TTL:
        _narration_cache = (time.monotonic(), bool(get_flag_store().get("narration_enabled", False)))
    return _narration_cache[1]


def set_narration(on: bool) -> None:
    global _narration_cache
    get_flag_store().set("narration_enabled", on)
    _narration_cache = (time.monotonic(), on)


def card(b: dict) -> dict:
    return {
        "slug": b["slug"],
        "title": b["title"],
        "author": b["author"],
        "cover_url": b.get("cover_url"),
        "year": b.get("year"),
        "genres": b.get("genres", []),
        "has_narration": bool(b.get("has_narration")) and narration_enabled(),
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


# A suggestion row needs this many books the member hasn't seen higher up the Library (or owns);
# with fewer it has run out, and the warmest genre after it takes its place.
MIN_FRESH = 4
# The first books of a row count as seen for the rows below it.
ROW_HEAD = 8


def _catalog_rows(
    reader: dict | None, books: list[dict], day: int, taste: Taste | None = None, country: str | None = None,
) -> list[tuple[str, str, list[dict]]]:
    """Every Library row in order, as (id, title, its books). Cheap: cards are made only for the
    page of a row that is asked for.

    From the top: the member's list (less the books they're reading, which Continue reading has),
    pinned rows, popular in their country, Top in each genre they picked, Popular in each language
    they picked (when they picked more than one), Where to start and With audiobooks (while narration is on), then every
    other genre, warmest to the picked ones first (the genre web, discovery.py). Suggestion rows
    leave out books the member owns; a book near the start of one row moves to the back of rows
    below it; and a row with fewer than MIN_FRESH new books has run out and is left out, so the
    next-warmest genre takes its place."""
    taste = taste or Taste()
    rows: list[tuple[str, str, list[dict]]] = []
    owned: set[str] = set()
    if reader is not None:
        by_slug = _own_books(reader, books, country)
        reading = {p["book"] for p in get_progress_store().recent(reader["sub"], CONTINUE_LIMIT)}
        mine = [by_slug[i["book"]] for i in reader["my_list"] if i["book"] in by_slug]
        owned = {b["slug"] for b in mine}
        rest = [b for b in mine if b["slug"] not in reading]
        if rest:
            rows.append(("my-list", "More on your list", rest))

    langs_on = set(taste.languages)
    pool = [b for b in books if (b.get("language") or "en") in langs_on]
    scores, _ = discovery.popularity()

    # Candidate rows in the order they'd show unpinned: (id, title, books ranked).
    cands: list[tuple[str, str, list[dict]]] = []

    def add(row_id: str, title: str, picked: list[dict], by: dict[str, float] | None = None) -> None:
        if picked:
            cands.append((row_id, title, discovery.ranked(picked, by or scores, row_id, day)))

    local_scores, local_events = discovery.popularity(country) if country else ({}, 0)
    if country and local_events >= discovery.COUNTRY_MIN_EVENTS:
        add(f"popular-{country.lower()}", discovery.country_title(country), pool, local_scores)
    else:
        add("popular", "Popular on bookd", pool)

    def genre_row(genre: str) -> None:
        add(f"genre-{discovery.genre_slug(genre)}", f"Top in {genre}", [b for b in pool if genre in b.get("genres", [])])

    for g in taste.genres:
        genre_row(g)
    if len(taste.languages) > 1:
        for code in taste.languages:
            add(f"lang-{code}", f"Popular in {languages.name(code)}", [b for b in books if (b.get("language") or "en") == code])
    featured = [b for b in pool if b.get("featured")]
    if not taste.genres:
        add("start-here", "Where to start", featured)
    if narration_enabled():
        add("narrated", "With audiobooks", [b for b in pool if b.get("has_narration")])
    web = discovery.genre_web(books)
    for g, _warmth in web.after(list(taste.genres)):
        genre_row(g)
    if taste.genres:
        add("start-here", "Where to start", featured)

    # Pinned rows go first, in the order pinned.
    pins = {r: i for i, r in enumerate(taste.pinned)}
    cands.sort(key=lambda c: pins.get(c[0], len(pins)))

    seen: set[str] = set()
    for row_id, title, picked in cands:
        picked = [b for b in picked if b["slug"] not in owned]
        fresh = [b for b in picked if b["slug"] not in seen]
        if len(fresh) < MIN_FRESH and row_id not in pins:
            continue
        picked = fresh + [b for b in picked if b["slug"] in seen]
        if not picked:
            continue
        rows.append((row_id, title, picked[:ROW_LIMIT]))
        seen.update(b["slug"] for b in picked[:ROW_HEAD])
    return rows


def _genre_fallback(row_id: str, books: list[dict], day: int) -> tuple[str, str, list[dict]] | None:
    """A genre's row on its own, when the Library left it out for this member (a book page's
    "More like this" asks for genre rows by id)."""
    genre = discovery.GENRE_BY_SLUG.get(row_id.removeprefix("genre-")) if row_id.startswith("genre-") else None
    if genre is None:
        return None
    picked = [b for b in books if genre in b.get("genres", [])]
    scores, _ = discovery.popularity()
    return (row_id, f"Top in {genre}", discovery.ranked(picked, scores, row_id, day)[:ROW_LIMIT]) if picked else None


def _row_page(row_id: str, title: str, picked: list[dict], offset: int, limit: int) -> dict:
    end = offset + limit
    return {
        "id": row_id,
        "title": title,
        "books": [card(b) for b in picked[offset:end]],
        "total": len(picked),
        "next_offset": end if end < len(picked) else None,
    }


def _today() -> int:
    # Same hero and shelf picks all day, different ones tomorrow.
    return int(time.time() // 86_400)


def catalog(
    reader: dict | None,
    country: str | None = None,
    row_offset: int = 0,
    row_limit: int = CATALOG_ROWS_MAX,
    book_limit: int = ROW_LIMIT,
    taste: Taste | None = None,
) -> dict:
    """The Library, a few rows at a time, each row's first `book_limit` books. The hero and
    "Continue reading" come with the first page only. `taste`: the genres and languages the
    member picked and the rows they pinned (Taste() for none)."""
    books = [b for b in _books() if available(b, country)]
    day = _today()
    specs = _catalog_rows(reader, books, day, taste, country)
    end = row_offset + row_limit

    hero_doc = None
    continue_reading: list[dict] = []
    if row_offset == 0:
        featured = [b for b in books if b.get("featured")]
        hero = featured[day % len(featured)] if featured else (books[0] if books else None)
        hero_doc = (get_catalog_store().book(hero["slug"]) or hero) if hero else None
        if reader is not None:
            by_slug = _own_books(reader, books, country)
            for p in get_progress_store().recent(reader["sub"], CONTINUE_LIMIT):
                b = by_slug.get(p["book"])
                if b:
                    continue_reading.append(
                        {**card(b), "progress": progress_doc(p, b.get("chapter_count", 0))}
                    )

    return {
        "hero": (
            {**card(hero_doc), "description": hero_doc.get("description", "")} if hero_doc else None
        ),
        "continue_reading": continue_reading,
        "rows": [_row_page(i, t, picked, 0, book_limit) for i, t, picked in specs[row_offset:end]],
        "next_row_offset": end if end < len(specs) else None,
    }


def catalog_row(
    row_id: str, reader: dict | None, country: str | None, offset: int, limit: int, taste: Taste | None = None,
) -> dict | None:
    """More of one Library row, for scrolling it sideways. None if there is no such row today."""
    books = [b for b in _books() if available(b, country)]
    day = _today()
    for i, t, picked in _catalog_rows(reader, books, day, taste, country):
        if i == row_id:
            return _row_page(i, t, picked, offset, limit)
    alone = _genre_fallback(row_id, books, day)
    return _row_page(*alone, offset, limit) if alone else None


def library_options(country: str | None) -> dict:
    """What the welcome questions offer: each genre and language with books here, and how many."""
    books = [b for b in _books() if available(b, country) and not b.get("disabled")]
    per_genre = {g: 0 for g in discovery.GENRES}
    per_lang: dict[str, int] = {}
    for b in books:
        for g in b.get("genres", []):
            if g in per_genre:
                per_genre[g] += 1
        code = b.get("language") or "en"
        per_lang[code] = per_lang.get(code, 0) + 1
    return {
        "genres": [{"slug": discovery.genre_slug(g), "name": g, "count": n} for g, n in per_genre.items() if n],
        "languages": [
            {"code": c, "name": languages.LANGUAGES[c][0], "own_name": languages.LANGUAGES[c][1], "count": per_lang[c]}
            for c in languages.LANGUAGES
            if per_lang.get(c)
        ],
    }


def search(q: str, country: str | None = None, offset: int = 0, limit: int = SEARCH_LIMIT) -> dict:
    """Books whose title, author, genre, tag or language matches, a page at a time."""
    # Long enough for any title or author.
    q = q.strip()[:100]
    if not q:
        return {"results": [], "next_offset": None}
    langs = languages.codes_matching(q)
    # Some matches may be hidden in the reader's country: ask the store for spare.
    want = offset + limit + 1
    found = get_catalog_store().search(q, want * 2, langs or None)
    shown = [b for b in found if available(b, country)][:want]
    return {
        "results": [card(b) for b in shown[offset : offset + limit]],
        "next_offset": offset + limit if len(shown) > offset + limit else None,
    }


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
    prog = get_progress_store().get(reader["sub"], slug) if reader else None
    # Imported here: sharing imports this module.
    from application.bookd import prices, sharing

    share = sharing.share_state(reader["sub"], reader, slug) if reader else {"shareable": False, "shared_by_me": False, "shared_by": None}
    tracks = []
    for t in b.get("tracks", []) if narration_enabled() else []:
        # Track n opens when chapter n does. LibriVox track numbers don't always match the
        # chapters; the rule goes by the index anyway.
        lock = chapter_lock(access, t["idx"])
        tracks.append({
            "idx": t["idx"],
            "title": t["title"],
            # Signed per request, so a URL only works for a few hours and only reaches people who can listen.
            "url": playable_url(t["url"]) if lock is None else None,
            "duration_sec": t.get("duration_sec"),
            "locked": lock,
        })
    return {
        **card(b),
        "description": b.get("description", ""),
        "chapters": [
            {**c, "locked": chapter_lock(access, c["idx"])}
            for c in b.get("chapters", [])
        ],
        "narration": {
            # Null whenever any track opens: old builds block the whole player on a lock and play
            # only tracks with a url.
            "locked": None if not tracks or any(t["locked"] is None for t in tracks) else tracks[0]["locked"],
            "tracks": tracks,
        },
        "in_my_list": access.in_library,
        "liked": bool(reader) and get_like_store().is_liked(reader["sub"], "book", slug),
        "likes": get_like_store().count("book", slug),
        # every chapter opens for them (old builds)
        "unlocked": access.in_library or access.owner or access.lent or access.shared,
        "add_cost": access.add_cost,
        "bought": bool(reader) and slug in bought(reader),
        "kept": bool(b.get("kept")),
        "approval": access.approval,
        "price": prices.price_of(b, prices.book_price()) if prices.market_enabled() else None,
        # the shared shelf of a Duo or Family, which only has books from the catalog
        "shareable": share["shareable"] and not b.get("disabled"),
        "shared_by_me": share["shared_by_me"],
        "shared_by": share["shared_by"],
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
