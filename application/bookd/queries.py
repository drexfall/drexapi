import time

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
]
SEARCH_LIMIT = 50
CONTINUE_LIMIT = 20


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
    books = get_catalog_store().books()
    by_slug = {b["slug"]: b for b in books}
    featured = [b for b in books if b.get("featured")]
    # Same hero all day, a different one tomorrow.
    day = int(time.time() // 86_400)
    hero = featured[day % len(featured)] if featured else (books[0] if books else None)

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

    if featured:
        rows.append(
            {
                "id": "start-here",
                "title": "Where to start",
                "books": [card(b) for b in featured],
            }
        )
    narrated = [card(b) for b in books if b.get("has_narration")]
    if narrated:
        rows.append({"id": "narrated", "title": "With audiobooks", "books": narrated})
    for genre in GENRE_ROWS:
        in_genre = [card(b) for b in books if genre in b.get("genres", [])]
        if in_genre:
            rows.append(
                {
                    "id": f"genre-{genre.lower().replace(' ', '-')}",
                    "title": genre,
                    "books": in_genre,
                }
            )

    return {
        "hero": (
            {**card(hero), "description": hero.get("description", "")} if hero else None
        ),
        "continue_reading": continue_reading,
        "rows": rows,
    }


def search(q: str) -> dict:
    # Long enough for any title or author.
    q = q.strip()[:100]
    if not q:
        return {"results": []}
    return {"results": [card(b) for b in get_catalog_store().search(q, SEARCH_LIMIT)]}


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
