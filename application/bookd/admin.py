"""The bookd admin panel's reads and writes: the dashboard's numbers, members, and switching books
off, limiting them by country, retagging or pricing them. Paying authors is in earnings.py."""

import re
from datetime import datetime, timedelta, timezone

from application.bookd import earnings, plans, prices, queries
from application.bookd.visibility import clean_tags, tags_of
from domain.bookd.tiers import TIER_IDS, TIERS, plan_of
from infrastructure.config import get_settings
from infrastructure.persistence.accounts import get_profile_store
from infrastructure.persistence.bookd import (
    get_catalog_store,
    get_progress_store,
    get_reader_store,
    get_review_store,
)
from infrastructure.persistence.bookd_ops import get_event_store, get_message_store
from infrastructure.persistence.bookd_social import (
    get_follow_store,
    get_report_store,
    get_snippet_store,
    get_suspension_store,
)
from infrastructure.persistence.bookd_studio import get_manuscript_store

# Event types the app may send (POST /bookd/events).
EVENT_TYPES = {"book_view", "read", "download", "share", "genre_click", "tag_view", "search"}
MAX_COUNTRIES = 250
# The most members one search looks through: profiles are drexapi-wide, so a short search can match
# far more people than bookd has.
SEARCH_MAX = 1000
# How many days of a period readers came back on, as the dashboard groups them.
_FREQUENCY = (("1 day", 1, 1), ("2 or 3 days", 2, 3), ("4 to 7 days", 4, 7), ("8 days or more", 8, 10_000))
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


def counts() -> dict:
    """What waits for an admin: books sent for review, open reports, unread messages, authors to pay."""
    return {
        "review": get_manuscript_store().count_status("in_review"),
        "reports": get_report_store().open_count(),
        "messages": sum(get_message_store().counts().values()),
        "payouts": earnings.waiting(),
    }


def _window(days: int) -> tuple[list[str], list[str] | None]:
    """The period's days, and as many days before it to compare with: None when events that old are
    already deleted (Settings.bookd_events_days)."""
    if 2 * days > get_settings().bookd_events_days:
        return _days(days), None
    both = _days(2 * days)
    return both[days:], both[:days]


def _readers_in(active: list[list[str]], window: list[str]) -> int:
    """Readers with any activity in the window, from each one's active days."""
    first, last = window[0], window[-1]
    return sum(1 for days in active if any(first <= d <= last for d in days))


def _series(window: list[str], per_day: dict, active: dict, joined: dict) -> list[dict]:
    return [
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
        for d in window
    ]


_SUMMED = ("views", "reads", "downloads", "searches", "signups")


def stats(days: int, utc_offset: int = 0) -> dict:
    """`utc_offset`: minutes the admin's clock is ahead of UTC, for the hours readers are active."""
    ev = get_event_store()
    readers = get_reader_store()
    window, before = _window(days)
    span = len(window) + len(before or [])
    since = (datetime.now(timezone.utc) - timedelta(days=span)).isoformat()

    per_day: dict[str, dict[str, int]] = {}
    for r in ev.daily(span):
        per_day.setdefault(r["day"], {})[r["type"]] = r["n"]
    active = {r["day"]: r["n"] for r in ev.daily_readers(span)}
    joined = {r["day"]: r["n"] for r in readers.signups(since)}
    series = _series(window, per_day, active, joined)
    earlier = _series(before, per_day, active, joined) if before else []
    reader_days = ev.reader_days(span)
    came = [sum(1 for d in seen if d >= window[0]) for seen in reader_days]

    # Stored plans come grouped by (tier, plan_v, family): ids without plan_v are from before plans
    # v2, so each group maps through plan_of before they're added up.
    tiers: dict[str, int] = {}
    for g in readers.tiers():
        key = plan_of(g)[0]
        tiers[key] = tiers.get(key, 0) + g["n"]
    books = queries._books()
    every = list(EVENT_TYPES)
    waiting = counts()
    return {
        "days": days,
        "totals": {
            "members": readers.count(),
            "paid_members": sum(n for t, n in tiers.items() if TIERS[t].price > 0),
            "active_readers": _readers_in(reader_days, window),
            "reviews": get_review_store().total(),
            "books": len(books),
            "books_disabled": sum(1 for b in books if b.get("disabled")),
            "books_geo_limited": sum(1 for b in books if (b.get("geo") or {}).get("countries")),
            "new_messages": waiting["messages"],
            "in_review": waiting["review"],
            "open_reports": waiting["reports"],
            **{k: sum(x[k] for x in series) for k in _SUMMED},
        },
        "previous": {
            "active_readers": _readers_in(reader_days, before),
            **{k: sum(x[k] for x in earlier) for k in _SUMMED},
        } if before else None,
        "members_by_tier": [
            {"tier": t, "family": TIERS[t].group, "name": TIERS[t].name, "n": n}
            for t, n in sorted(tiers.items(), key=lambda kv: (-kv[1], TIER_IDS.index(kv[0])))
        ],
        "series": series,
        "previous_series": earlier,
        "frequency": [{"name": name, "n": sum(1 for n in came if lo <= n <= hi)} for name, lo, hi in _FREQUENCY],
        "hours": ev.by_hour(days, ["book_view", "read"], utc_offset),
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


def _member_row(r: dict, profile: dict, suspended: bool) -> dict:
    last = get_progress_store().recent(r["sub"], 1)
    tier, family = plan_of(r)
    return {
        "id": r["id"],
        "email": profile.get("email"),
        "username": profile.get("username"),
        "name": profile.get("display_name"),
        "tier": tier,
        "family": family,
        "suspended": suspended,
        "joined_at": r["created_at"],
        "last_read_at": last[0]["updated_at"] if last else None,
        "library": len(r.get("my_list") or []),
        "reviews": get_review_store().count_by_sub(r["sub"]),
    }


def members(offset: int, limit: int, q: str = "", tier: str | None = None, suspended: bool = False) -> dict:
    """Members newest first, with their profile, stored plan, reviews, last read, and whether they're
    suspended. `q` looks in names, usernames and emails; `tier` and `suspended` narrow the list."""
    profiles, q = get_profile_store(), q.strip()
    subs: list[str] | None = [d["sub"] for d in profiles.search(q, SEARCH_MAX)] if q else None
    if suspended:
        held = get_suspension_store().subs()
        subs = held if subs is None else [s for s in subs if s in set(held)]
    rows, total = get_reader_store().find_page(offset, limit, subs, tier)
    held = get_suspension_store().among([r["sub"] for r in rows])
    return {
        "total": total,
        "members": [_member_row(r, profiles.get_by_sub(r["sub"]) or {}, r["sub"] in held) for r in rows],
        "next_offset": offset + limit if offset + limit < total else None,
    }


def member(rid: str) -> dict | None:
    """One member: their row, their plan, and what they've made public or been reported for. What they
    read, what's in their library and their drafts stay theirs, so none of it is here."""
    r = get_reader_store().get(rid)
    if r is None:
        return None
    sub = r["sub"]
    held = get_suspension_store().get(sub)
    plan = plans.effective(r)
    author = r.get("author") or {}
    return {
        **_member_row(r, get_profile_store().get_by_sub(sub) or {}, held is not None),
        "suspended_at": held["at"] if held else None,
        "deactivated_at": r.get("deactivated_at"),
        "term": r.get("term"),
        "renews_at": r.get("renews_at"),
        "auto_renew": bool(r.get("auto_renew")),
        "adds_used": len(queries.adds_this_month(r)),
        "adds_allowed": plan.adds,
        "profile_public": bool(r.get("profile_public")),
        "pen_name": author.get("pen_name") if author.get("enabled") else None,
        "snippets": get_snippet_store().count_by_author(sub),
        "followers": get_follow_store().count_followers(sub),
        "following": get_follow_store().count_following(sub),
        "books": [
            {"slug": d["slug"], "title": d["title"]}
            for d in get_manuscript_store().by_owner(sub) if d.get("live") and d.get("slug")
        ],
        "reports": get_report_store().count_about(sub),
    }


def admin_card(b: dict) -> dict:
    geo = b.get("geo") or {}
    return {
        **queries.card(b),
        "enabled": not b.get("disabled"),
        "withdrawn": bool(b.get("withdrawn_by_author")),
        "kept": bool(b.get("kept")),
        "geo": {"mode": geo.get("mode", "block"), "countries": list(geo.get("countries") or [])},
        "tags_edited": bool(b.get("tags_edited")),
        "source": b.get("source") or None,
        "price": b.get("price") or None,
        "by_author": bool(b.get("manuscript")),
        "earns": b.get("earns") or None,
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


def book_stats(slug: str, days: int) -> dict | None:
    """One book's readers over a period and the period before, and its ratings of all time."""
    if get_catalog_store().book(slug) is None:
        return None
    ev, only = get_event_store(), [slug]
    window, before = _window(days)
    span = len(window) + len(before or [])
    per_day: dict[str, dict[str, int]] = {}
    for r in ev.daily(span, only):
        per_day.setdefault(r["day"], {})[r["type"]] = r["n"]
    active = {r["day"]: r["n"] for r in ev.daily_readers(span, only)}
    reader_days = ev.reader_days(span, only)
    kinds = {"views": "book_view", "reads": "read", "downloads": "download", "shares": "share"}

    def totals(of: list[str]) -> dict:
        return {
            **{k: sum(per_day.get(d, {}).get(t, 0) for d in of) for k, t in kinds.items()},
            "readers": _readers_in(reader_days, of),
        }

    summary = get_review_store().summary(slug)
    return {
        "slug": slug,
        "days": days,
        "totals": totals(window),
        "previous": totals(before) if before else None,
        "series": [
            {"day": d, **{k: per_day.get(d, {}).get(t, 0) for k, t in kinds.items()}, "readers": active.get(d, 0)}
            for d in window
        ],
        "countries": [{"name": r["key"], "n": r["n"]} for r in ev.top(days, "country", list(kinds.values()), 8, only)],
        "platforms": [{"name": r["key"], "n": r["n"]} for r in ev.top(days, "platform", list(kinds.values()), 5, only)],
        "ratings": {
            "count": summary.get("count", 0),
            "average": summary.get("average"),
            "histogram": summary.get("histogram") or [0] * 10,
        },
    }


# Leaves a book's price as it is: None already means the usual price.
KEEP_PRICE = -1


def update_book(
    slug: str, enabled: bool | None, geo: dict | None, tags: list[str] | None, price: int | None = KEEP_PRICE
) -> dict | None:
    """`price` in paise; None goes back to the usual price (prices.book_price). Only for a book bookd
    brought in: an author prices their own (earnings.choose)."""
    store = get_catalog_store()
    b = store.book(slug)
    if b is None:
        return None
    fields: dict = {}
    if enabled is not None:
        if enabled and b.get("withdrawn_by_author"):
            # Only its author puts it back in the catalog. This opens it again for whoever bought it.
            fields["kept"] = True
        else:
            fields.update(disabled=not enabled, kept=False, hidden_with_owner=False)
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
    if price != KEEP_PRICE:
        if b.get("manuscript"):
            raise AdminInvalid("This book's author decides what it costs.")
        try:
            fields["price"] = None if price is None else prices.check(price)
        except prices.PriceInvalid as exc:
            raise AdminInvalid(str(exc))
    if fields:
        store.update_book(slug, fields)
        queries.refresh_books()
    return admin_card({**b, **fields})
