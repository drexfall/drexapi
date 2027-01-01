"""/bookd/admin: the admin panel's API. Only callers whose Auth0 token grants admin:bookd."""

from fastapi import APIRouter, Depends, Query

from api.bookd import schemas as s
from api.bookd.router import BookdError, member
from api.deps import Principal
from api.permissions import BOOKD_ADMIN
from application.bookd import admin, admin_log, prices, social
from application.bookd.service import get_bookd_app
from infrastructure.persistence.bookd_ops import get_message_store


def require_admin(p: Principal = Depends(member)) -> Principal:
    if not p.can(BOOKD_ADMIN):
        raise BookdError(403, "forbidden", "Only bookd admins can do that.")
    return p


router = APIRouter(prefix="/bookd/admin", tags=["bookd admin"], dependencies=[Depends(require_admin)])


@router.get("/counts", response_model=s.AdminCounts)
def counts():
    """What waits for an admin, for the panel's menu: books to review, open reports, unread messages,
    authors to pay."""
    return admin.counts()


@router.get("/stats", response_model=s.AdminStats)
def stats(
    days: int = Query(default=30, ge=1, le=365),
    utc_offset: int = Query(default=0, ge=-840, le=840, alias="utcOffset", description="Minutes your clock is ahead of UTC, for `hours`"),
):
    """The dashboard: members, plans, usage by day beside the period before, how often readers come
    back and at what hours, the most opened and downloaded books, the most browsed genres and tags,
    countries and platforms."""
    return admin.stats(days, utc_offset)


@router.get("/books", response_model=s.AdminBooks)
def books(
    q: str = "",
    status: str = Query(default="all", pattern="^(all|disabled|geo)$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Every book, switched off or not, with its country rule, tags, and 30 days of views and
    downloads."""
    return admin.books(q, status, offset, limit)


@router.patch("/books/{slug}", response_model=s.AdminBook, responses={400: {"model": s.ApiError}, 404: {"model": s.ApiError}})
def update_book(slug: str, body: s.AdminBookPatch, p: Principal = Depends(require_admin)):
    """Switch a book on or off, set its country rule, replace its tags, or set its price in the
    Marketplace (null: the usual price; 400 for a book by one of bookd's authors, who set their own).
    A book its author took out only goes on or off for the readers who bought it: the author alone
    puts it back in the catalog. Takes effect at once."""
    priced = "price" in body.model_fields_set
    try:
        out = admin.update_book(
            slug,
            body.enabled,
            body.geo.model_dump() if body.geo else None,
            body.tags,
            body.price if priced else admin.KEEP_PRICE,
        )
    except admin.AdminInvalid as exc:
        raise BookdError(400, "invalid_body", str(exc))
    if out is None:
        raise BookdError(404, "not_found", "That book isn't in the catalog.")
    if body.enabled is not None:
        only = "For readers who bought it" if out["withdrawn"] else ""
        admin_log.record(p.sub, "book_on" if body.enabled else "book_off", "book", slug, out["title"], detail=only)
    if body.geo is not None:
        rule = out["geo"]
        places = ", ".join(rule["countries"])
        admin_log.record(p.sub, "book_countries", "book", slug, out["title"], detail=f"{rule['mode']} {places}" if places else "")
    if body.tags is not None:
        admin_log.record(p.sub, "book_tags", "book", slug, out["title"], detail=", ".join(out["tags"]))
    if priced:
        admin_log.record(p.sub, "book_price", "book", slug, out["title"], detail=prices.show(out["price"]) if out["price"] else "")
    return out


@router.get("/books/{slug}/stats", response_model=s.AdminBookStats, responses={404: {"model": s.ApiError}})
def book_stats(slug: str, days: int = Query(default=30, ge=1, le=365)):
    """One book's readers over a period and the one before, its countries, platforms and ratings."""
    out = admin.book_stats(slug, days)
    if out is None:
        raise BookdError(404, "not_found", "That book isn't in the catalog.")
    return out


@router.get("/members", response_model=s.AdminMembers)
def members(
    q: str = Query(default="", max_length=100, description="Part of a name, username or email"),
    tier: str | None = Query(default=None, pattern="^(casual|enthusiast|bookworm|psychotic|duo|family)$"),
    suspended: bool = False,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Members newest first, with plan, Library size, reviews, when they last read, and whether
    they're suspended."""
    return admin.members(offset, limit, q, tier, suspended)


@router.get("/members/{rid}", response_model=s.AdminMemberDetail, responses={404: {"model": s.ApiError}})
def member_detail(rid: str):
    """One member's plan, and what they've made public or been reported for. Never what they read."""
    out = admin.member(rid)
    if out is None:
        raise BookdError(404, "not_found", "No member has that id.")
    return out


@router.get("/log", response_model=s.AdminLog)
def activity_log(offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=200)):
    """What admins did, newest first: books switched off or retagged, reports closed, members
    suspended, books published or sent back, settings changed."""
    return admin_log.page(offset, limit)


@router.get("/messages", response_model=s.Messages)
def messages(
    kind: str | None = Query(default=None, pattern="^(dmca|request|feedback)$"),
    status: str | None = Query(default=None, pattern="^(new|done)$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
):
    rows, total = get_message_store().page(kind, status, offset, limit)
    return {"total": total, "messages": rows, "next_offset": offset + limit if offset + limit < total else None}


@router.patch("/messages/{mid}", response_model=s.Message, responses={404: {"model": s.ApiError}})
def set_message_status(mid: str, body: s.MessageStatusIn, p: Principal = Depends(require_admin)):
    doc = get_message_store().set_status(mid, body.status)
    if doc is None:
        raise BookdError(404, "not_found", "No such message.")
    admin_log.record(p.sub, f"message_{body.status}", "message", mid, doc["kind"])
    return doc


# --- reports and comments (author snippets) ---


@router.get("/reports", response_model=s.AdminReports)
def reports(
    status: str | None = Query(default="open", pattern="^(open|removed|dismissed)$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Reported snippets, comments and profiles, newest first, with what was reported as it is now."""
    return social.admin_reports(status, offset, limit)


@router.post("/reports/{rid}/resolve", response_model=s.AdminReport, responses={404: {"model": s.ApiError}})
def resolve_report(rid: str, body: s.ReportResolveIn, p: Principal = Depends(require_admin)):
    """remove takes the content down and closes every open report of it; dismiss closes this one."""
    try:
        out = social.resolve_report(get_bookd_app(), rid, body.action)
    except social.SocialNotFound as exc:
        raise BookdError(404, "not_found", str(exc))
    by = ((out.get("content") or {}).get("by") or {}).get("name") or ""
    admin_log.record(p.sub, f"report_{out['status']}", out["kind"], out["target"], by, detail=out["reason"])
    return out


# Settings that are a number, not a switch.
_AMOUNTS = ("book_price", "author_share", "view_rate", "payout_min")


@router.get("/settings", response_model=s.SocialSettings)
def get_social_settings():
    return social.settings()


@router.put("/settings", response_model=s.SocialSettings, responses={400: {"model": s.ApiError}})
def put_social_settings(body: s.SocialSettingsIn, p: Principal = Depends(require_admin)):
    """feedEnabled false switches the feed off for everyone, at once: no feed, snippets, comments,
    reactions or follows (403 feed_off), and the app makes the Library home. Nothing is deleted.
    commentsEnabled false pauses new comments everywhere, at once. layoutToggleEnabled true shows the web
    app's width button (off by default: every page fits the centred column). narrationEnabled true
    brings the recorded audiobooks (off by default: no book has one). marketplaceEnabled true opens the
    Marketplace, and with it managers and asking first in a Duo or Family (off by default). bookPrice is
    what a book costs there, in paise, unless it has a price of its own. authorEarningsEnabled true lets
    authors earn from their books (off by default): authorShare is their percent of a sale, viewRate what a
    view pays and payoutMin what they have to be owed before bookd pays them, both in paise. A field left
    out stays as it is."""
    before = social.settings()
    try:
        now = social.set_settings(
            feed_on=body.feed_enabled,
            comments_on=body.comments_enabled,
            layout_toggle_on=body.layout_toggle_enabled,
            narration_on=body.narration_enabled,
            marketplace_on=body.marketplace_enabled,
            book_price=body.book_price,
            earnings_on=body.author_earnings_enabled,
            author_share=body.author_share,
            view_rate=body.view_rate,
            payout_min=body.payout_min,
        )
    except prices.PriceInvalid as exc:
        raise BookdError(400, "invalid_body", str(exc))
    for name, value in now.items():
        if before[name] == value:
            continue
        if name in _AMOUNTS:
            shown = f"{value}%" if name == "author_share" else prices.show(value)
            admin_log.record(p.sub, "price_set", "setting", name, name.replace("_", " "), detail=shown)
        else:
            admin_log.record(p.sub, "setting_on" if value else "setting_off", "setting", name, name.removesuffix("_enabled"))
    return now
