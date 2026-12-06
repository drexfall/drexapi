from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from api.bookd import schemas as s
from api.deps import Principal, require_principal
from application.accounts import get_accounts_app
from application.bookd import queries
from application.bookd.service import (
    Bookd,
    PaymentRejected,
    PaymentUnavailable,
    UnlockRefused,
    billing,
    get_bookd_app,
)
from domain.bookd.tiers import (
    GUEST_CHAPTERS,
    SUGGESTED_TIER,
    TIERS,
    chapter_lock,
    monthly_unlocks,
)
from infrastructure.config import Settings, get_settings
from infrastructure.persistence.bookd import get_catalog_store, get_newsletter_store

PREFIX = "/bookd"


class BookdError(Exception):
    def __init__(
        self, status_code: int, error: str, message: str, reason: str | None = None
    ):
        super().__init__(message)
        self.status_code = status_code
        self.body = {
            "error": error,
            "message": message,
            **({"reason": reason} if reason else {}),
        }


async def bookd_error_handler(_request: Request, exc: BookdError) -> JSONResponse:
    return JSONResponse(exc.body, status_code=exc.status_code)


def bookd_validation_handler(default):
    """400 {error: invalid_body} under /bookd, FastAPI's default 422 elsewhere."""

    async def handler(request: Request, exc: RequestValidationError):
        if not request.url.path.startswith(PREFIX + "/"):
            return await default(request, exc)
        first = exc.errors()[0] if exc.errors() else None
        where = ".".join(str(p) for p in (first or {}).get("loc", ())[1:]) or "body"
        message = f"{where}: {first['msg']}" if first else "Invalid request."
        return JSONResponse(
            {"error": "invalid_body", "message": message}, status_code=400
        )

    return handler


def _not_found() -> BookdError:
    return BookdError(404, "not_found", "That book isn't in the catalog.")


# --- who is asking ---


def _principal(authorization: str | None, settings: Settings) -> Principal:
    try:
        return require_principal(authorization, settings)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            raise BookdError(401, "unauthorized", "Sign in first.")
        # provisioning refused, e.g. the Auth0 email isn't verified yet
        raise BookdError(exc.status_code, "forbidden", str(exc.detail))


def member(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> Principal:
    return _principal(authorization, settings)


def maybe_member(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> Principal | None:
    """Signed-out browsing works; a bad or expired token counts as signed out."""
    if not authorization:
        return None
    try:
        return _principal(authorization, settings)
    except BookdError:
        return None


def _app() -> Bookd:
    return get_bookd_app()


def _reader(p: Principal | None, app: Bookd) -> dict | None:
    return app.ensure(p.sub) if p else None


def _me(p: Principal, reader: dict) -> dict:
    profile = get_accounts_app().get_by_sub(p.sub) or {}
    ns = get_settings().auth0_claims_namespace
    name = (
        profile.get("display_name")
        or p.raw.get("name")
        or p.raw.get(f"{ns}name")
        or profile.get("username")
        or (p.email.split("@")[0] if p.email else "")
        or "Reader"
    )
    return queries.me(
        user_id=profile.get("id", reader["id"]),
        email=p.email,
        name=name,
        reader=reader,
        avatar_url=profile.get("avatar_url"),
        username=profile.get("username") or p.username,
    )


router = APIRouter(prefix=PREFIX, tags=["bookd"])


# --- plans ---


@router.get("/plans", response_model=s.Plans)
def plans():
    """The plans on sale, in order, with what a visitor without an account gets."""
    return {
        "plans": [t.doc() for t in TIERS.values()],
        "guest_chapters": GUEST_CHAPTERS,
        "suggested": SUGGESTED_TIER,
    }


# --- newsletter ---


@router.post("/newsletter", response_model=s.Ok, responses={400: {"model": s.ApiError}})
def newsletter(body: s.NewsletterIn):
    """Add an address to the newsletter list. The same answer whether or not it was
    already on it, so the form can't be used to find out who is."""
    get_newsletter_store().subscribe(body.email.lower(), body.source)
    return {"ok": True}


# --- catalog ---


@router.get("/catalog", response_model=s.Catalog)
def catalog(p: Principal | None = Depends(maybe_member), app: Bookd = Depends(_app)):
    return queries.catalog(_reader(p, app))


@router.get("/search", response_model=s.SearchResults)
def search(q: str = ""):
    return queries.search(q)


@router.get(
    "/books/{slug}", response_model=s.BookDetail, responses={404: {"model": s.ApiError}}
)
def book(
    slug: str, p: Principal | None = Depends(maybe_member), app: Bookd = Depends(_app)
):
    detail = queries.book_detail(slug, _reader(p, app))
    if detail is None:
        raise _not_found()
    return detail


@router.get(
    "/books/{slug}/chapters/{idx}",
    response_model=s.ChapterContent,
    responses={
        400: {"model": s.ApiError},
        403: {"model": s.ApiError},
        404: {"model": s.ApiError},
    },
)
def chapter(
    slug: str,
    idx: str,
    p: Principal | None = Depends(maybe_member),
    app: Bookd = Depends(_app),
):
    if not idx.isdigit():
        raise BookdError(400, "bad_index", "Chapter numbers start at 0.")
    n = int(idx)
    b = get_catalog_store().book(slug)
    if not b:
        raise _not_found()
    lock = chapter_lock(queries.access_for(_reader(p, app), slug), n)
    if lock:
        raise BookdError(403, "locked", "This chapter is locked.", lock)
    c = get_catalog_store().chapter(slug, n)
    if not c:
        raise BookdError(404, "not_found", "This book doesn't have that chapter.")
    return {
        "book": {
            "slug": b["slug"],
            "title": b["title"],
            "author": b["author"],
            "chapter_count": b.get("chapter_count", 0),
            "language": b.get("language") or "en",
        },
        "idx": c["idx"],
        "title": c["title"],
        "paragraphs": c["paragraphs"],
    }


@router.post(
    "/books/{slug}/unlock",
    response_model=s.UnlockResult,
    responses={403: {"model": s.ApiError}},
)
def unlock(slug: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """Spend one of the month's unlocks on a book. No plan sells unlocks now: plans that open
    every chapter answer unlocked, the others are told to upgrade."""
    tier = app.ensure(p.sub)["tier"]
    allowed = monthly_unlocks(tier)
    if allowed is None:
        return {"unlocked": True, "unlocks_used": 0, "unlocks_allowed": None}
    if allowed == 0:
        raise BookdError(
            403, "locked", "Your plan only includes the first chapters.", "upgrade"
        )
    if not queries.book_exists(slug):
        raise _not_found()
    try:
        used = app.unlock(p.sub, slug)
    except UnlockRefused as exc:
        if exc.reason == "upgrade":
            raise BookdError(
                403, "locked", "Your plan only includes the first chapters.", "upgrade"
            )
        raise BookdError(
            403,
            "locked",
            f"You've used your {exc.allowed} books for this month.",
            "limit_reached",
        )
    return {"unlocked": True, "unlocks_used": used, "unlocks_allowed": allowed}


# --- the member ---


@router.get("/me", response_model=s.Me)
def get_me(p: Principal = Depends(member), app: Bookd = Depends(_app)):
    return _me(p, app.ensure(p.sub))


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
def erase_me(p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """Deletes the member's bookd data: plan, list, progress, unlocks. Their
    drexapi profile and Auth0 login stay (DELETE /account/me/delete removes those).
    Store rules (Google Play, Apple) require an in-app way to do this."""
    app.erase(p.sub)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/me/list/{slug}", response_model=s.ListState)
def list_add(slug: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
    if not queries.book_exists(slug):
        raise _not_found()
    app.add_to_list(p.sub, slug)
    return {"in_my_list": True}


@router.delete("/me/list/{slug}", response_model=s.ListState)
def list_remove(slug: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
    if not queries.book_exists(slug):
        raise _not_found()
    app.remove_from_list(p.sub, slug)
    return {"in_my_list": False}


@router.put("/me/progress/{slug}", response_model=s.Ok)
def put_progress(
    slug: str,
    body: s.ProgressIn,
    p: Principal = Depends(member),
    app: Bookd = Depends(_app),
):
    count = queries.chapter_count(slug)
    if count is None:
        raise _not_found()
    if body.chapter_idx >= count:
        raise BookdError(400, "bad_index", "This book doesn't have that chapter.")
    app.save_progress(p.sub, slug, body.chapter_idx, body.paragraph)
    return {"ok": True}


def _payments_down() -> BookdError:
    return BookdError(
        500, "payments_unavailable", "Payments aren't working right now. Try again soon."
    )


@router.post(
    "/me/subscription",
    response_model=s.MeAfterPlanChange,
    responses={500: {"model": s.ApiError}},
)
def change_plan(
    body: s.SubscriptionIn, p: Principal = Depends(member), app: Bookd = Depends(_app)
):
    """Change plan. A free plan applies at once (checkout null). A paid one answers with a
    Razorpay order for the app's checkout modal; the plan starts at /me/subscription/verify."""
    app.ensure(p.sub)
    try:
        reader, checkout = billing.change_tier(app, p.sub, body.tier)
    except PaymentUnavailable:
        raise _payments_down()
    return {**_me(p, reader), "checkout": checkout}


@router.post(
    "/me/subscription/verify",
    response_model=s.Me,
    responses={400: {"model": s.ApiError}, 500: {"model": s.ApiError}},
)
def verify_payment(
    body: s.PaymentProofIn, p: Principal = Depends(member), app: Bookd = Depends(_app)
):
    """What Razorpay Checkout's handler returned: checks the signature, then grants the plan."""
    try:
        reader = billing.confirm(
            app,
            p.sub,
            body.razorpay_order_id,
            body.razorpay_payment_id,
            body.razorpay_signature,
        )
    except PaymentRejected as exc:
        raise BookdError(400, "payment_rejected", str(exc))
    except PaymentUnavailable:
        raise _payments_down()
    return _me(p, reader)
