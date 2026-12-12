"""The bookd admin panel's reads and writes: the dashboard's numbers, members, and switching books
off, limiting them by country, or retagging them."""

import re
from datetime import datetime, timedelta, timezone

from application.bookd import queries
from application.bookd.visibility import clean_tags, tags_of
from domain.bookd.tiers import TIER_IDS, TIERS, plan_of
from infrastructure.persistence.bookd import (
    get_catalog_store,
    get_progress_store,
    get_reader_store,
    get_review_store,
)
from infrastructure.persistence.bookd_ops import get_event_store, get_message_store

# Event types the app may send (POST /bookd/events).
EVENT_TYPES = {"book_view", "read", "download", "share", "genre_click", "tag_view", "search"}
MAX_COUNTRIES = 250
_COUNTRY = re.compile(r"^[A-Z]{2}$")


class AdminInvalid(ValueError):
    pass


def _days(n: int) -> list[str]:
    """The last n days, oldest first, in UTC as events and sign-ups are dated."""
    today = datetime.now(timezone.utc).date()
    return [(today - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


def _titled(rows: list[dict]) -> list[dict]:
    """[{key: slug, n}] -> [{slug, title, author, n}]."""
    by_slug = queries._books_by_slug()
    out = []
    for r in rows:
        b = by_slug.get(r["key"])
        if b:
            out.append({"slug": b["slug"], "title": b["title"], "author": b["author"], "n": r["n"]})
    return out


def stats(days: int) -> dict:
    ev = get_event_store()
    readers = get_reader_store()
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    per_day: dict[str, dict[str, int]] = {}
    for r in ev.daily(days):
        per_day.setdefault(r["day"], {})[r["type"]] = r["n"]
    active = {r["day"]: r["n"] for r in ev.daily_readers(days)}
    joined = {r["day"]: r["n"] for r in readers.signups(since)}
    series = [
        {
            "day": d,
            "views": per_day.get(d, {}).get("book_view", 0),
            "reads": per_day.get(d, {}).get("read", 0),
            "downloads": per_day.get(d, {}).get("download", 0),
            "genre_clicks": per_day.get(d, {}).get("genre_click", 0) + per_day.get(d, {}).get("tag_view", 0),
            "searches": per_day.get(d, {}).get("search", 0),
            "active_readers": active.get(d, 0),
            "signups": joined.get(d, 0),
        }
        for d in _days(days)
    ]

    # Stored plans come grouped by (tier, plan_v, family): ids without plan_v are from before plans
    # v2, so each group maps through plan_of before they're added up.
    tiers: dict[str, int] = {}
    for g in readers.tiers():
        key = plan_of(g)[0]
        tiers[key] = tiers.get(key, 0) + g["n"]
    books = queries._books()
    every = list(EVENT_TYPES)
    return {
        "days": days,
        "totals": {
            "members": readers.count(),
            "paid_members": sum(n for t, n in tiers.items() if TIERS[t].price > 0),
            "active_readers": ev.readers(days),
            "reviews": get_review_store().total(),
            "books": len(books),
            "books_disabled": sum(1 for b in books if b.get("disabled")),
            "books_geo_limited": sum(1 for b in books if (b.get("geo") or {}).get("countries")),
            "views": sum(x["views"] for x in series),
            "downloads": sum(x["downloads"] for x in series),
            "new_messages": sum(get_message_store().counts().values()),
        },
        "members_by_tier": [
            {"tier": t, "family": TIERS[t].group, "name": TIERS[t].name, "n": n}
            for t, n in sorted(tiers.items(), key=lambda kv: (-kv[1], TIER_IDS.index(kv[0])))
        ],
        "series": series,
        "top_books": _titled(ev.top(days, "book", ["book_view"], 10)),
        "top_downloads": _titled(ev.top(days, "book", ["download"], 10)),
        "top_genres": [{"name": r["key"], "n": r["n"]} for r in ev.top(days, "genre", ["genre_click", "book_view"], 10)],
        # Tag pages are counted by slug; show the tag's name.
        "top_tags": [
            {"name": queries._tag_index().get(r["key"], (r["key"], []))[0], "n": r["n"]}
            for r in ev.top(days, "tag", ["tag_view"], 10)
        ],
        "countries": [{"name": r["key"], "n": r["n"]} for r in ev.top(days, "country", every, 12)],
        "platforms": [{"name": r["key"], "n": r["n"]} for r in ev.top(days, "platform", every, 5)],
    }


def members(offset: int, limit: int, profile_of, suspended_of=None) -> dict:
    """Members newest first, with their profile (`profile_of(sub)`), stored plan, reviews, last read,
    and whether they're suspended (`suspended_of(sub)`)."""
    readers = get_reader_store()
    rows = []
    for r in readers.page(offset, limit + 1)[:limit]:
        profile = profile_of(r["sub"]) or {}
        last = get_progress_store().recent(r["sub"], 1)
        tier, family = plan_of(r)
        rows.append({
            "id": r["id"],
            "email": profile.get("email"),
            "username": profile.get("username"),
            "name": profile.get("display_name"),
            "tier": tier,
            "family": family,
            "suspended": bool(suspended_of(r["sub"])) if suspended_of else False,
            "joined_at": r["created_at"],
            "last_read_at": last[0]["updated_at"] if last else None,
            "library": len(r.get("my_list") or []),
            "reviews": get_review_store().count_by_sub(r["sub"]),
        })
    total = readers.count()
    return {"total": total, "members": rows, "next_offset": offset + limit if offset + limit < total else None}


def admin_card(b: dict) -> dict:
    geo = b.get("geo") or {}
    return {
        **queries.card(b),
        "enabled": not b.get("disabled"),
        "geo": {"mode": geo.get("mode", "block"), "countries": list(geo.get("countries") or [])},
        "tags_edited": bool(b.get("tags_edited")),
        "source": b.get("source") or None,
    }


def books(q: str, status: str, offset: int, limit: int, days: int = 30) -> dict:
    needle = q.strip().lower()
    rows = [
        b for b in queries._books()
        if (not needle or needle in b["title"].lower() or needle in b["author"].lower() or needle in b["slug"])
        and (
            status == "all"
            or (status == "disabled" and b.get("disabled"))
            or (status == "geo" and (b.get("geo") or {}).get("countries"))
        )
    ]
    page = rows[offset : offset + limit]
    slugs = [b["slug"] for b in page]
    views = get_event_store().counts_for_books(days, slugs, "book_view")
    downloads = get_event_store().counts_for_books(days, slugs, "download")
    return {
        "total": len(rows),
        "books": [{**admin_card(b), "views": views.get(b["slug"], 0), "downloads": downloads.get(b["slug"], 0)} for b in page],
        "next_offset": offset + limit if offset + limit < len(rows) else None,
    }


def update_book(slug: str, enabled: bool | None, geo: dict | None, tags: list[str] | None) -> dict | None:
    store = get_catalog_store()
    b = store.book(slug)
    if b is None:
        return None
    fields: dict = {}
    if enabled is not None:
        fields["disabled"] = not enabled
    if geo is not None:
        mode = geo.get("mode", "block")
        if mode not in ("block", "allow"):
            raise AdminInvalid("A country rule either blocks the countries or allows only them.")
        countries = sorted({str(c).strip().upper() for c in geo.get("countries") or []})
        bad = [c for c in countries if not _COUNTRY.match(c)]
        if bad:
            raise AdminInvalid(f"Not a two-letter country code: {', '.join(bad[:5])}.")
        if len(countries) > MAX_COUNTRIES:
            raise AdminInvalid("Too many countries.")
        if mode == "allow" and not countries:
            mode = "block"  # "allow nowhere" would hide it everywhere: that's what disabling is for
        fields["geo"] = {"mode": mode, "countries": countries}
    if tags is not None:
        fields["tags"] = clean_tags(tags) or tags_of({"genres": b.get("genres", [])})
        fields["tags_edited"] = True
    if fields:
        store.update_book(slug, fields)
        queries.refresh_books()
    return admin_card({**b, **fields})
