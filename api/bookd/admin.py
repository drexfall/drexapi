"""/bookd/admin: the admin panel's API. Only callers whose Auth0 token grants admin:bookd."""

from fastapi import APIRouter, Depends, Query

from api.bookd import schemas as s
from api.bookd.router import BookdError, member
from api.deps import Principal
from api.permissions import BOOKD_ADMIN
from application.accounts import get_accounts_app
from application.bookd import admin, social
from application.bookd.service import get_bookd_app
from infrastructure.persistence.bookd_ops import get_message_store


def require_admin(p: Principal = Depends(member)) -> Principal:
    if not p.can(BOOKD_ADMIN):
        raise BookdError(403, "forbidden", "Only bookd admins can do that.")
    return p


router = APIRouter(prefix="/bookd/admin", tags=["bookd admin"], dependencies=[Depends(require_admin)])


@router.get("/stats", response_model=s.AdminStats)
def stats(days: int = Query(default=30, ge=1, le=365)):
    """The dashboard: members, plans, usage by day, the most opened and downloaded books, the most
    browsed genres and tags, countries and platforms."""
    return admin.stats(days)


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
def update_book(slug: str, body: s.AdminBookPatch):
    """Switch a book on or off, set its country rule, or replace its tags. Takes effect at once."""
    try:
        out = admin.update_book(
            slug,
            body.enabled,
            body.geo.model_dump() if body.geo else None,
            body.tags,
        )
    except admin.AdminInvalid as exc:
        raise BookdError(400, "invalid_body", str(exc))
    if out is None:
        raise BookdError(404, "not_found", "That book isn't in the catalog.")
    return out


@router.get("/members", response_model=s.AdminMembers)
def members(offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=200)):
    """Members newest first, with plan, Library size, reviews, when they last read, and whether
    they're suspended."""
    return admin.members(offset, limit, get_accounts_app().get_by_sub, social.is_suspended)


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
def set_message_status(mid: str, body: s.MessageStatusIn):
    doc = get_message_store().set_status(mid, body.status)
    if doc is None:
        raise BookdError(404, "not_found", "No such message.")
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
def resolve_report(rid: str, body: s.ReportResolveIn):
    """remove takes the content down and closes every open report of it; dismiss closes this one."""
    try:
        return social.resolve_report(get_bookd_app(), rid, body.action)
    except social.SocialNotFound as exc:
        raise BookdError(404, "not_found", str(exc))


@router.get("/settings", response_model=s.SocialSettings)
def get_social_settings():
    return social.settings()


@router.put("/settings", response_model=s.SocialSettings)
def put_social_settings(body: s.SocialSettingsIn):
    """feedEnabled false switches the feed off for everyone, at once: no feed, snippets, comments,
    reactions or follows (403 feed_off), and the app makes the Library home. Nothing is deleted.
    commentsEnabled false pauses new comments everywhere, at once. layoutToggleEnabled true shows the web
    app's width button (off by default: every page fits the centred column). A field left out stays as it is."""
    return social.set_settings(
        feed_on=body.feed_enabled,
        comments_on=body.comments_enabled,
        layout_toggle_on=body.layout_toggle_enabled,
    )
