import hmac
import ipaddress
import logging
import re
from urllib.parse import urlsplit

import requests
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from api.bookd import schemas as s
from api.deps import Principal, require_principal
from api.permissions import BOOKD_ADMIN
from application.accounts import get_accounts_app
from application.bookd import discovery, earnings, epub_export, goodreads, queries, reading, reviews, studio
from application.bookd import landing_covers as landing
from application.bookd import plans as plan_rules
from application.bookd.queries import chapter_lock
from application.bookd.visibility import available, country_from, geo_allows, tags_of
from application.bookd.service import (
    Bookd,
    OrderRefused,
    PaymentRejected,
    PaymentUnavailable,
    PlanRefused,
    QuotaReached,
    billing,
    get_bookd_app,
    stop_renewals,
)
from domain.bookd.tiers import (
    DUO_SEATS,
    FAMILY_SEATS,
    GUEST_CHAPTERS,
    LIFETIME_PAID_MONTHS,
    PREVIEW_CHAPTERS,
    RECURRING_TERMS,
    SUGGESTED_TIER,
    TIERS,
    YEARLY_PAID_MONTHS,
    add_period,
    sells,
)
from infrastructure.config import Settings, get_settings
from infrastructure.persistence.bookd import get_catalog_store
from infrastructure.persistence.bookd_health import database_ok
from infrastructure.persistence.bookd_ops import get_event_store, get_message_store, reader_uid
from infrastructure.persistence.bookd_social import get_library_prefs_store
from infrastructure.ratelimit import RateLimited, limiter

PREFIX = "/bookd"

log = logging.getLogger(__name__)


class BookdError(Exception):
    def __init__(
        self,
        status_code: int,
        error: str,
        message: str,
        reason: str | None = None,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.headers = headers
        self.body = {
            "error": error,
            "message": message,
            **({"reason": reason} if reason else {}),
        }


async def bookd_error_handler(_request: Request, exc: BookdError) -> JSONResponse:
    return JSONResponse(exc.body, status_code=exc.status_code, headers=exc.headers)


def _private_origin(origin: str) -> bool:
    """http(s)://localhost, or a loopback, private-network or Tailscale (100.64/10) address, any port."""
    host = urlsplit(origin).hostname or ""
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10")


async def bookd_origin_guard(request: Request, call_next):
    """Browsers on other websites may not call /bookd (Settings.bookd_origins; the word `private`
    there also lets in localhost and local-network addresses, for testing on phones). Requests that
    carry no Origin, the phone apps' and servers', pass: this is no lock against other programs."""
    path = request.url.path
    if path == PREFIX or path.startswith(PREFIX + "/"):
        origin = (request.headers.get("origin") or "").rstrip("/")
        allowed = get_settings().bookd_origin_list()
        ok = origin in allowed or ("private" in allowed and _private_origin(origin))
        if origin and "*" not in allowed and not ok:
            return JSONResponse(
                {"error": "forbidden_origin", "message": "This website can't use the bookd API."},
                status_code=403,
            )
    return await call_next(request)


# --- where a request comes from ---


def client_ip(request: Request) -> str:
    """Cloudflare's view of the client when the API sits behind it, else uvicorn's (which reads
    X-Forwarded-For with --proxy-headers)."""
    return (
        request.headers.get("cf-connecting-ip")
        or (request.client.host if request.client else "")
        or "unknown"
    )


def request_country(request: Request) -> str | None:
    return country_from(request.headers.get(get_settings().bookd_country_header))


def rate_limit(name: str, who: str, limit: int, window: float) -> None:
    """At most `limit` calls of `name` by `who` in `window` seconds, else 429."""
    try:
        limiter.hit(f"{name}:{who}", limit, window)
    except RateLimited as exc:
        wait = exc.retry_after
        when = f"{wait} seconds" if wait < 120 else f"{round(wait / 60)} minutes"
        raise BookdError(
            429,
            "rate_limited",
            f"That's a lot of requests. Try again in {when}.",
            headers={"Retry-After": str(wait)},
        )


def _who(request: Request, p: Principal | None) -> str:
    return f"sub:{p.sub}" if p else f"ip:{client_ip(request)}"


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


def new_client(request: Request) -> bool:
    """App builds from plans v2 on send X-Bookd-Client: 2 on every request. Older builds send
    nothing, and some routes treat them more carefully."""
    return request.headers.get("x-bookd-client") == "2"


_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


def _limit_message(tier: str) -> str:
    """"You've used your 15 books for December. You get more on 1 January." A Duo or Family
    shares its books, so it says whose they were."""
    month = int(add_period()[5:7])
    t = TIERS[tier]  # type: ignore[index]
    used = f"Your {t.name} has used its {t.adds} books" if t.group else f"You've used your {t.adds} books"
    return f"{used} for {_MONTHS[month - 1]}. You get more on 1 {_MONTHS[month % 12]}."


def _lock_error(lock: str, access: "queries.Access") -> BookdError:
    """403 locked for a chapter, an EPUB or narration past the free chapters."""
    if lock == "sign_in":
        return BookdError(403, "locked", f"Sign in to read past chapter {PREVIEW_CHAPTERS}.", lock)
    if lock == "limit_reached":
        # Only plans with a monthly allowance get here.
        return BookdError(403, "locked", _limit_message(access.tier), lock)
    if access.approval == "pending":
        return BookdError(403, "locked", "You asked for this book. It opens once someone says yes.", lock)
    if access.approval == "needed":
        return BookdError(403, "locked", "Ask for this book to keep reading.", lock)
    if access.approval == "off":
        return BookdError(403, "locked", "Someone who runs your group has to add this book for you.", lock)
    return BookdError(403, "locked", "Add this book to your library to keep reading.", lock)


def open_book(slug: str, request: Request, p: Principal | None) -> dict:
    """The stored book, if this reader may open it: 404 when it's not in the catalog or switched
    off (admins still see those, and whoever bought a book its author took out keeps it), 451 when
    it isn't available in their country."""
    b = get_catalog_store().book(slug)
    if not b or (b.get("disabled") and not (p and (p.can(BOOKD_ADMIN) or queries.keeps(_app().ensure(p.sub), b)))):
        raise _not_found()
    if not geo_allows(b, request_country(request)) and not (p and p.can(BOOKD_ADMIN)):
        raise BookdError(451, "unavailable_in_region", "This book isn't available where you are.")
    return b


# --- who is asking ---


def _principal(authorization: str | None, settings: Settings) -> Principal:
    try:
        return require_principal(authorization, settings)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            # The app only needs to know it is signed out; why the token was refused goes to the log.
            if authorization:
                log.warning("bookd: token refused: %s", exc.detail)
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


def _reviewer(p: Principal) -> dict:
    """How the member appears beside their reviews, which anyone can read. Only names they chose
    for their drexapi profile: Auth0's `name` is often their email address."""
    profile = get_accounts_app().get_by_sub(p.sub) or {}
    username = profile.get("username") or p.username or None
    names = [profile.get("display_name"), username]
    return {
        "name": next((n for n in names if n and "@" not in n), None) or "Reader",
        "username": username,
        "avatar_url": profile.get("avatar_url") or None,
    }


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
        is_admin=p.can(BOOKD_ADMIN),
    )


router = APIRouter(prefix=PREFIX, tags=["bookd"])


# --- plans ---


@router.get("/plans", response_model=s.Plans)
def plans():
    """The plans on sale, in order, with their prices for a month, a year and for life, and the
    chapters everyone reads free."""
    return {
        "plans": [t.doc(narration=queries.narration_enabled()) for t in TIERS.values()],
        "offers": plan_rules.offers(),
        "preview_chapters": PREVIEW_CHAPTERS,
        "guest_chapters": GUEST_CHAPTERS,
        "suggested": SUGGESTED_TIER,
        "yearly_paid_months": YEARLY_PAID_MONTHS,
        "lifetime_paid_months": LIFETIME_PAID_MONTHS,
        "family_seats": FAMILY_SEATS,
        "duo_seats": DUO_SEATS,
    }


# --- catalog ---


def _split(v: str | None) -> list[str] | None:
    return None if v is None else [x for x in v.split(",") if x.strip()][:40]


def _taste(p: Principal | None, genres: str | None, langs: str | None, pins: str | None) -> discovery.Taste:
    """What the Library suggests from: the query's genres, langs and pins when it sends any (a
    guest's, kept on their device, or a member's as the app has them), else a member's saved
    answers, else nothing picked (English)."""
    if genres is not None or langs is not None or pins is not None:
        return discovery.clean(_split(genres), _split(langs), _split(pins))
    saved = get_library_prefs_store().get(p.sub) if p else None
    if saved:
        return discovery.clean(saved.get("genres"), saved.get("languages"), saved.get("pinned"))
    return discovery.Taste()


@router.get("/catalog", response_model=s.Catalog)
def catalog(
    request: Request,
    row_offset: int = Query(default=0, ge=0),
    rows: int = Query(default=queries.CATALOG_ROWS_MAX, ge=0, le=queries.CATALOG_ROWS_MAX),
    books: int = Query(default=queries.ROW_LIMIT, ge=0, le=queries.ROW_PAGE_MAX),
    genres: str | None = Query(default=None, max_length=600),
    langs: str | None = Query(default=None, max_length=200),
    pins: str | None = Query(default=None, max_length=600),
    p: Principal | None = Depends(maybe_member),
    app: Bookd = Depends(_app),
):
    """The Library: `rows` rows from `row_offset`, each with its first `books` books (more from
    /catalog/rows/{id}). The hero and "Continue reading" come with the first page only. genres
    (genre slugs), langs (language codes) and pins (row ids), comma-separated, say what the reader
    picked; without them a member's saved answers apply."""
    taste = _taste(p, genres, langs, pins)
    return queries.catalog(_reader(p, app), request_country(request), row_offset, rows, books, taste)


@router.get("/library/options", response_model=s.LibraryOptions)
def library_options(request: Request):
    """The genres and languages the welcome questions offer: those with books here."""
    return queries.library_options(request_country(request))


def _prefs_doc(sub: str) -> dict:
    saved = get_library_prefs_store().get(sub)
    if not saved:
        return discovery.taste_doc(discovery.Taste())
    t = discovery.clean(saved.get("genres"), saved.get("languages"), saved.get("pinned"))
    return discovery.taste_doc(t, saved.get("set_at"))


@router.get("/me/library-prefs", response_model=s.LibraryPrefs)
def get_library_prefs(p: Principal = Depends(member)):
    """The genres and languages the member picked, and the Library rows they pinned."""
    return _prefs_doc(p.sub)


@router.put("/me/library-prefs", response_model=s.LibraryPrefs, responses={429: {"model": s.ApiError}})
def put_library_prefs(body: s.LibraryPrefsIn, p: Principal = Depends(member)):
    """Save the welcome questions' answers or a change from Settings; only the fields sent change.
    Unknown genres, languages and malformed row ids are dropped. 120 an hour."""
    rate_limit("library-prefs", f"sub:{p.sub}", 120, 3600)
    now = _prefs_doc(p.sub)
    t = discovery.clean(
        body.genres if body.genres is not None else now["genres"],
        body.languages if body.languages is not None else now["languages"],
        body.pinned if body.pinned is not None else now["pinned"],
    )
    saved = get_library_prefs_store().put(
        p.sub, [discovery.genre_slug(g) for g in t.genres], list(t.languages), list(t.pinned)
    )
    return discovery.taste_doc(t, saved["set_at"])


@router.get(
    "/catalog/rows/{row_id}", response_model=s.CatalogRow, responses={404: {"model": s.ApiError}}
)
def catalog_row(
    row_id: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=queries.ROW_PAGE_MAX, ge=1, le=queries.ROW_PAGE_MAX),
    genres: str | None = Query(default=None, max_length=600),
    langs: str | None = Query(default=None, max_length=200),
    pins: str | None = Query(default=None, max_length=600),
    p: Principal | None = Depends(maybe_member),
    app: Bookd = Depends(_app),
):
    """More books of one Library row, as the reader scrolls along it. Send the same genres, langs
    and pins as /catalog, so the row is the same one."""
    taste = _taste(p, genres, langs, pins)
    row = queries.catalog_row(row_id, _reader(p, app), request_country(request), offset, limit, taste)
    if row is None:
        raise BookdError(404, "not_found", "There is no such row.")
    return row


# --- the landing page's covers ---


def jobs_token(authorization: str | None = Header(default=None)) -> None:
    """Only bookd's scheduled jobs: `Authorization: Bearer <BOOKD_JOBS_TOKEN>`."""
    token = get_settings().bookd_jobs_token
    scheme, _, given = (authorization or "").partition(" ")
    if not token or scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode(), token.encode()):
        raise BookdError(401, "unauthorized", "This needs the jobs token.")


@router.get("/landing/covers", response_model=s.LandingCovers, responses={404: {"model": s.ApiError}})
def landing_covers(response: Response):
    """The landing page's pictures of covers (application/bookd/landing_covers.py): where each one is on
    ImageKit, how its covers are laid out, and the shelf's books. Made by POST /landing/generate; 404
    before the first."""
    try:
        got = landing.manifest()
    except LookupError:
        raise BookdError(404, "not_found", "There are no covers to show.")
    # Asked for again on each visit: it names the pictures' versions, and they change.
    response.headers["Cache-Control"] = "no-cache"
    return got


@router.post(
    "/landing/generate",
    response_model=s.LandingGenerated,
    dependencies=[Depends(jobs_token)],
    responses={401: {"model": s.ApiError}, 409: {"model": s.ApiError}, 424: {"model": s.ApiError}},
)
def landing_generate():
    """Makes the landing page's pictures from today's catalog and uploads them to ImageKit. For a weekly
    job. Answers when they are up, which can take a minute. `changed` false: the covers are the same as
    last time, so nothing was uploaded. On any error the page keeps the pictures it had."""
    try:
        return landing.generate()
    except landing.Busy:
        raise BookdError(409, "busy", "The pictures are being made right now.")
    except landing.NoImageKit:
        raise BookdError(409, "no_imagekit", "ImageKit isn't configured (IMAGEKIT_PRIVATE).")
    except LookupError:
        raise BookdError(409, "no_covers", "The catalog has no covers to show.")
    except landing.TooFewCovers as exc:
        raise BookdError(424, "too_few_covers", str(exc))
    except (requests.RequestException, RuntimeError) as exc:
        log.warning("landing covers: upload failed: %s", exc)
        raise BookdError(424, "upload_failed", "ImageKit didn't take the pictures. The last ones stay.")


# --- health ---


@router.get("/health", include_in_schema=False)
def bookd_health():
    """Whether bookd can serve: drexapi answers and bookd's database does too. The app looks here to
    decide whether to show the maintenance screen (web) or offline mode (phones); drexapi's own
    /health says only that the process is up."""
    ok = database_ok()
    return JSONResponse({"ok": ok}, status_code=200 if ok else 503, headers={"Cache-Control": "no-store"})


@router.get("/search", response_model=s.SearchResults)
def search(
    request: Request,
    q: str = "",
    offset: int = Query(default=0, ge=0, le=500),
    limit: int = Query(default=queries.SEARCH_LIMIT, ge=1, le=queries.SEARCH_LIMIT),
):
    return queries.search(q, request_country(request), offset, limit)


@router.get("/tags", response_model=s.Tags)
def tags():
    """The tags with the most books."""
    return queries.popular_tags()


@router.get("/tags/{slug}", response_model=s.TagBooks, responses={404: {"model": s.ApiError}})
def tag_books(
    slug: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=queries.TAG_PAGE, ge=1, le=100),
):
    page = queries.tag_books(slug, request_country(request), offset, limit)
    if page is None:
        raise BookdError(404, "not_found", "No book has that tag.")
    return page


@router.get(
    "/books/{slug}", response_model=s.BookDetail, responses={404: {"model": s.ApiError}}
)
def book(
    slug: str,
    request: Request,
    p: Principal | None = Depends(maybe_member),
    app: Bookd = Depends(_app),
):
    b = open_book(slug, request, p)
    return queries.book_detail(slug, _reader(p, app), b)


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
    request: Request,
    p: Principal | None = Depends(maybe_member),
    app: Bookd = Depends(_app),
):
    if not idx.isdigit():
        raise BookdError(400, "bad_index", "Chapter numbers start at 0.")
    n = int(idx)
    b = open_book(slug, request, p)
    # The free chapters open for everyone: no need to look the member up.
    if n >= PREVIEW_CHAPTERS:
        access = queries.access_for(_reader(p, app), slug)
        lock = chapter_lock(access, n)
        if lock:
            raise _lock_error(lock, access)
    c = get_catalog_store().chapter(slug, n)
    if not c:
        raise BookdError(404, "not_found", "This book doesn't have that chapter.")
    # What the author gave this chapter for itself rides with its entry on the book.
    own = next((x for x in b.get("chapters", []) if x.get("idx") == n), {})
    return {
        "book": {
            "slug": b["slug"],
            "title": b["title"],
            "author": b["author"],
            "chapter_count": b.get("chapter_count", 0),
            "language": b.get("language") or "en",
            "paper": b.get("paper"),
            "look": b.get("look"),
        },
        "idx": c["idx"],
        "title": c["title"],
        "paragraphs": c["paragraphs"],
        "format": c.get("format"),
        "paper": own.get("paper"),
        "look": own.get("look"),
    }


def _add_book(
    slug: str, request: Request, response: Response, p: Principal, app: Bookd, *, free_only: bool
) -> dict:
    """Add a book to the member's library, for PUT /me/list/{slug} and POST /books/{slug}/unlock.
    Returns a ListState. `free_only`: old app builds, whose Save button gives no warning, only get
    the adds that cost nothing (in the library already, or added earlier this month)."""
    # Imported here: sharing imports plans and queries.
    from application.bookd import sharing

    open_book(slug, request, p)
    reader = app.ensure(p.sub)
    e = plan_rules.effective(reader)
    if queries.in_library(reader, slug):
        return {"in_my_list": True, "usage": queries.usage_for(reader, e)}
    if free_only and slug not in queries.adds_this_month(reader) and slug not in queries.bought(reader):
        raise BookdError(
            403,
            "locked",
            "Adding this book uses one of your books for this month. Update bookd to add it.",
            "unlock",
        )
    if sharing.approval_for(p.sub, slug, reader, e):
        rate_limit("add_request", f"sub:{p.sub}", 30, 86_400)
        try:
            sharing.request_add(p.sub, slug)
        except sharing.SharingRefused as exc:
            code = "not_found" if exc.status == 404 else "refused"
            raise BookdError(exc.status, code, str(exc), exc.reason)
        response.status_code = status.HTTP_202_ACCEPTED
        return {"in_my_list": False, "pending": True}
    try:
        app.add_to_list(p.sub, slug, e)
    except QuotaReached:
        raise BookdError(403, "locked", _limit_message(e.tier), "limit_reached")
    return {"in_my_list": True, "usage": queries.usage_for(app.ensure(p.sub), e)}


_ADD_ERRORS = {202: {"model": s.ListState}, 403: {"model": s.ApiError}, 404: {"model": s.ApiError}, 429: {"model": s.ApiError}}


@router.post("/books/{slug}/unlock", response_model=s.UnlockResult, responses=_ADD_ERRORS)
def unlock(
    slug: str,
    request: Request,
    response: Response,
    p: Principal = Depends(member),
    app: Bookd = Depends(_app),
):
    """The same add as PUT /me/list/{slug} from a new build, for any client: old builds reach it only
    from their Unlock button, whose text says it uses one of the month's books."""
    out = _add_book(slug, request, response, p, app, free_only=False)
    usage = out.get("usage") or {}
    return {
        **out,
        "unlocked": out["in_my_list"],
        "unlocks_used": usage.get("unlocks_used", 0),
        "unlocks_allowed": usage.get("unlocks_allowed"),
    }


# --- the member ---


@router.get("/me", response_model=s.Me)
def get_me(p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """The app asks for this on sign-in, so a deactivated member who signs in again is reactivated here."""
    reader = app.ensure(p.sub)
    if reader.get("deactivated_at"):
        reader = app.reactivate(p.sub)
        studio.hide_owner(p.sub, False)
    return _me(p, reader)


@router.post("/me/deactivate", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_me(p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """Hides the member's profile, reviews, snippets, comments and published books until they
    sign in again (GET /me reactivates). Nothing is deleted, and a paid plan runs out as usual.
    The app signs out after this."""
    app.ensure(p.sub)
    app.deactivate(p.sub)
    studio.hide_owner(p.sub, True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
def erase_me(p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """Deletes the member's bookd data: plan, list, progress, unlocks. Their
    drexapi profile and Auth0 login stay (DELETE /account/me/delete removes those).
    Store rules (Google Play, Apple) require an in-app way to do this. An author's manuscripts
    and published books go too."""
    try:
        # Renewals stop first: nothing is erased while Razorpay could still charge them.
        stop_renewals(app, p.sub)
    except PaymentUnavailable:
        raise _payments_down()
    studio.erase_owner(p.sub)
    app.erase(p.sub)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/me/list/{slug}", response_model=s.ListState, responses=_ADD_ERRORS)
def list_add(
    slug: str,
    request: Request,
    response: Response,
    p: Principal = Depends(member),
    app: Bookd = Depends(_app),
):
    """Add a book to the library. It uses one of this month's books unless it was added earlier this
    month or bought: 403 locked / limit_reached when none are left. Someone who has to ask first (a
    family child, or a Duo's or Family's members with the Marketplace on) gets 202 {pending: true}
    and whoever runs their group is asked; 403 refused / ask_off when they can't ask. Old app builds
    (no X-Bookd-Client) only get the adds that cost nothing; the rest answer 403 locked / unlock."""
    return _add_book(slug, request, response, p, app, free_only=not new_client(request))


@router.delete("/me/list/{slug}", response_model=s.ListState)
def list_remove(slug: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
    if not queries.book_exists(slug):
        raise _not_found()
    app.remove_from_list(p.sub, slug)
    # A book that leaves the Library leaves the shared shelf too. Imported here: sharing imports queries.
    from application.bookd import sharing

    sharing.share_book(p.sub, app.ensure(p.sub), slug, False)
    return {"in_my_list": False}


@router.put("/me/progress/{slug}", response_model=s.Ok)
def put_progress(
    slug: str,
    body: s.ProgressIn,
    request: Request,
    background: BackgroundTasks,
    p: Principal = Depends(member),
    app: Bookd = Depends(_app),
):
    """Save the member's place. The first place saved in a book, from a new app build's reader
    (not the sign-in merge, which sends X-Bookd-Merge: 1), may post an "is reading" snippet. Past the
    free chapters of a book that's paid by the view, the day's first place saved is a view."""
    count = queries.chapter_count(slug)
    if count is None:
        raise _not_found()
    if body.chapter_idx >= count:
        raise BookdError(400, "bad_index", "This book doesn't have that chapter.")
    first = app.save_progress(p.sub, slug, body.chapter_idx, body.paragraph)
    if body.chapter_idx >= PREVIEW_CHAPTERS and earnings.paid_by_view(slug):
        # After the reply: a reader never waits for it.
        background.add_task(earnings.viewed, p.sub, slug, body.chapter_idx)
    if first and new_client(request) and request.headers.get("x-bookd-merge") != "1":
        # Social applies the member's rules (the switch, age, the daily cap). A status is never
        # worth failing the save for.
        try:
            from application.bookd import social

            social.reading_started(p.sub, app.ensure(p.sub), slug)
        except Exception:
            log.exception("bookd: reading status for %s failed", slug)
    return {"ok": True}


@router.put("/me/privacy", response_model=s.Me, responses={400: {"model": s.ApiError}})
def put_privacy(body: s.PrivacyIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """shareReading: whether "is reading" snippets go out to the member's followers."""
    rate_limit("privacy", f"sub:{p.sub}", 30, 3600)
    app.ensure(p.sub)
    return _me(p, app.set_share_reading(p.sub, body.share_reading))


def _avatar_change(p: Principal, app: Bookd, change) -> dict:
    """Runs a change to the member's picture and answers with their Me. A family child can't set
    one: it would show beside their reviews to anyone."""
    from application.accounts import ProvisioningError
    from application.bookd import sharing

    rate_limit("avatar", f"sub:{p.sub}", 30, 3600)
    reader = app.ensure(p.sub)
    if sharing.member_state(p.sub)["child"]:
        raise BookdError(403, "forbidden", "Child accounts can't change their picture.", "child")
    try:
        change()
    except studio.StudioInvalid as exc:
        raise BookdError(400, "invalid_body", str(exc))
    except ProvisioningError:
        raise BookdError(409, "no_profile", "Your profile isn't set up yet. Sign out and in again, then try again.")
    except RuntimeError:
        raise BookdError(500, "upload_failed", "The picture didn't upload. Try again in a minute.")
    return _me(p, reader)


@router.put(
    "/me/avatar",
    response_model=s.Me,
    responses={400: {"model": s.ApiError}, 403: {"model": s.ApiError}, 409: {"model": s.ApiError}, 429: {"model": s.ApiError}},
)
def put_avatar(body: s.AvatarIn, request: Request, p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """The member's picture: cut to a square, 512 px, shown wherever they appear in bookd."""
    from application.bookd import avatars

    return _avatar_change(p, app, lambda: avatars.set_avatar(p.sub, body.image, str(request.base_url)))


@router.delete("/me/avatar", response_model=s.Me, responses={403: {"model": s.ApiError}, 429: {"model": s.ApiError}})
def delete_avatar(p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """Take the member's picture off; their initial shows in its place."""
    from application.bookd import avatars

    return _avatar_change(p, app, lambda: avatars.remove_avatar(p.sub))


@router.post(
    "/me/age",
    response_model=s.Me,
    responses={400: {"model": s.ApiError}, 403: {"model": s.ApiError}, 429: {"model": s.ApiError}},
)
def confirm_age(body: s.AgeIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """Confirm 18 or over from a birth date, once: posting and commenting need it. 403 under_18
    otherwise, and 403 child for a family child. Only the confirmation is stored, never the date."""
    from application.bookd import sharing, social

    rate_limit("age", f"sub:{p.sub}", 10, 3600)
    reader = app.ensure(p.sub)
    if sharing.member_state(p.sub)["child"]:
        raise BookdError(403, "forbidden", "Child accounts can't confirm their age.", "child")
    if not reader.get("adult_confirmed_at"):
        try:
            adult = social.is_adult(body.birth_date)
        except social.SocialInvalid as exc:
            raise BookdError(400, "invalid_body", str(exc))
        if not adult:
            raise BookdError(403, "forbidden", "Posting and commenting are for people 18 and over.", "under_18")
        app.confirm_adult(p.sub)
        reader = app.ensure(p.sub)
    return _me(p, reader)


# --- reviews ---


@router.get(
    "/books/{slug}/reviews",
    response_model=s.BookReviews,
    responses={404: {"model": s.ApiError}},
)
def book_reviews(
    slug: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=50),
    p: Principal | None = Depends(maybe_member),
):
    """Rating summary, the signed-in reader's own review, then others' written reviews."""
    open_book(slug, request, p)
    return queries.book_reviews(slug, p.sub if p else None, offset, limit)


@router.get("/me/reviews", response_model=s.MyReviews)
def my_reviews(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=50),
    p: Principal = Depends(member),
):
    return queries.my_reviews(p.sub, offset, limit)


@router.get("/me/reading", response_model=s.Reading)
def my_reading(p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """The member's own reading in figures: their Library, how far they are in each book, their genres and ratings."""
    return reading.reading(p.sub, app.ensure(p.sub))


@router.put(
    "/me/reviews/{slug}",
    response_model=s.Review,
    responses={400: {"model": s.ApiError}, 404: {"model": s.ApiError}},
)
def put_review(
    slug: str,
    body: s.ReviewIn,
    request: Request,
    p: Principal = Depends(member),
    app: Bookd = Depends(_app),
):
    """Write or rewrite the member's review: a rating (0-100 %), text, or both; with tag
    ratings, the overall rating is their average."""
    rate_limit("review", f"sub:{p.sub}", 60, 3600)
    b = open_book(slug, request, p)
    try:
        doc = app.save_review(
            p.sub,
            slug,
            body.rating,
            body.text,
            body.spoiler,
            _reviewer(p),
            tags=[t.model_dump() for t in body.tags],
            book_tags=tags_of(b),
        )
    except reviews.ReviewInvalid as exc:
        raise BookdError(400, "invalid_review", str(exc))
    return reviews.public(doc, p.sub)


@router.delete("/me/reviews/{slug}", response_model=s.Ok)
def delete_review(slug: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
    # No catalog check: a review of a book since taken out can still be deleted.
    rate_limit("review", f"sub:{p.sub}", 60, 3600)
    app.delete_review(p.sub, slug)
    return {"ok": True}


@router.post(
    "/me/import/goodreads",
    response_model=s.GoodreadsReport,
    responses={400: {"model": s.ApiError}},
)
def import_goodreads(
    body: s.GoodreadsImportIn,
    request: Request,
    p: Principal = Depends(member),
    app: Bookd = Depends(_app),
):
    """A Goodreads library export: ratings and reviews become bookd reviews, shelved books go to
    the Library. With dryRun (the default) nothing changes: the reply says what would.
    12 calls an hour (a preview and an import are two)."""
    rate_limit("goodreads", f"sub:{p.sub}", 12, 3600)
    try:
        rows = goodreads.parse(body.csv)
    except goodreads.NotGoodreads as exc:
        raise BookdError(400, "not_goodreads", str(exc))
    if not rows:
        raise BookdError(400, "not_goodreads", "That Goodreads export has no books in it.")
    country = request_country(request)
    plan = goodreads.plan(rows, queries.catalog_index(), lambda b: available(b, country))
    report = plan.report(queries.card)
    if not body.dry_run:
        # Imported here: sharing imports plans and queries.
        from application.bookd import sharing

        app.ensure(p.sub)
        every = {x for r in rows for x in r.shelves}
        shelves = every if body.shelves is None else {x.lower() for x in body.shelves} & every
        report["applied"] = app.import_goodreads(
            p.sub, _reviewer(p), plan.matches, shelves, body.overwrite, blocked=sharing.add_rule(p.sub) != "add"
        )
    return report


# --- EPUB download ---


@router.get(
    "/books/{slug}/epub",
    responses={
        200: {"content": {"application/epub+zip": {}}},
        403: {"model": s.ApiError},
        404: {"model": s.ApiError},
        429: {"model": s.ApiError},
    },
)
def book_epub(
    slug: str,
    request: Request,
    p: Principal | None = Depends(maybe_member),
    app: Bookd = Depends(_app),
):
    """The book as an EPUB file, with the chapters the reader's plan opens. 20 an hour."""
    rate_limit("epub", _who(request, p), 20, 3600)
    b = open_book(slug, request, p)
    reader = _reader(p, app)
    access = queries.access_for(reader, slug)
    open_idx = [c["idx"] for c in b.get("chapters", []) if chapter_lock(access, c["idx"]) is None]
    if not open_idx:
        raise BookdError(403, "locked", "Your plan doesn't open any of this book yet.", "upgrade")
    store = get_catalog_store()
    chapters = [c for c in (store.chapter(slug, i) for i in open_idx) if c]
    total = len(b.get("chapters", []))
    note = None
    if len(chapters) < total:
        note = (
            f"This copy has {len(chapters)} of the book's {total} chapters: the ones your bookd plan "
            "opens. A plan with every book opens the rest; sign in on bookd to read on."
        )
    data = epub_export.build(
        {**b, "source_note": b.get("rights") or "Text in the public domain in the United States."},
        [{"idx": c["idx"], "title": c["title"], "paragraphs": c["paragraphs"], "format": c.get("format")} for c in chapters],
        locked_note=note,
        image=studio.image_bytes,
    )
    name = epub_export.file_name(b["title"])
    return Response(
        data,
        media_type="application/epub+zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "private, no-store",
        },
    )


# --- usage events (only from readers who agreed, and never with DNT or GPC) ---


@router.post("/events", status_code=status.HTTP_204_NO_CONTENT, responses={429: {"model": s.ApiError}})
def events(
    body: s.EventsIn,
    request: Request,
    p: Principal | None = Depends(maybe_member),
):
    """Usage for the admin dashboard: which books are opened, read, downloaded and shared, and
    which genres and tags are browsed. Stored without IP or account; see bookd_ops."""
    if request.headers.get("dnt") == "1" or request.headers.get("sec-gpc") == "1":
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    rate_limit("events", f"ip:{client_ip(request)}", 120, 60)
    known = queries._books_by_slug()
    country = request_country(request)
    uid = reader_uid(p.sub) if p else None
    rows = []
    for e in body.events:
        if e.book and e.book not in known:
            continue
        rows.append({
            "type": e.type,
            "book": e.book,
            "genre": e.genre,
            "tag": e.tag,
            "platform": body.platform,
            "country": country,
            "uid": uid,
        })
    get_event_store().add_many(rows)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- DMCA notices, book requests, feedback ---

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _message_fields(body: s.MessageIn) -> dict:
    """What each kind of message needs; raises 400 with what's missing."""
    def need(*names: str) -> None:
        missing = [n for n in names if not str(getattr(body, n)).strip()]
        if missing:
            raise BookdError(400, "invalid_body", f"Fill in: {', '.join(missing)}.")

    if body.email and not _EMAIL.match(body.email.strip()):
        raise BookdError(400, "invalid_body", "That email address doesn't look right.")
    if body.kind == "dmca":
        need("name", "email", "work", "urls", "signature")
        if not (body.good_faith and body.accurate):
            raise BookdError(400, "invalid_body", "A DMCA notice needs both statements.")
        keys = ("name", "email", "work", "urls", "signature", "good_faith", "accurate")
    elif body.kind == "request":
        need("title")
        keys = ("title", "author", "note")
    else:
        need("message")
        keys = ("topic", "message")
    return {k: (v.strip() if isinstance(v, str) else v) for k in keys if (v := getattr(body, k)) not in ("", None)}


@router.post(
    "/messages",
    response_model=s.Ok,
    responses={400: {"model": s.ApiError}, 401: {"model": s.ApiError}, 429: {"model": s.ApiError}},
)
def send_message(
    body: s.MessageIn,
    request: Request,
    p: Principal | None = Depends(maybe_member),
):
    """A DMCA notice, a request for a book, or feedback. Admins read them in the admin panel.
    Requests and feedback need a member, whose account says who sent them; a DMCA notice
    carries its own name and email. 5 an hour from one address."""
    if body.kind != "dmca" and p is None:
        raise BookdError(401, "unauthorized", "Sign in first.")
    fields = _message_fields(body)
    rate_limit("messages", f"ip:{client_ip(request)}", 5, 3600)
    get_message_store().add({
        "kind": body.kind,
        "fields": fields,
        "account": (p.email or p.username or None) if p else None,
        "country": request_country(request),
    })
    return {"ok": True}


def _payments_down() -> BookdError:
    return BookdError(
        500, "payments_unavailable", "Payments aren't working right now. Try again soon."
    )


@router.post(
    "/me/subscription",
    response_model=s.MeAfterPlanChange,
    responses={400: {"model": s.ApiError}, 409: {"model": s.ApiError}, 500: {"model": s.ApiError}},
)
def change_plan(
    body: s.SubscriptionIn, p: Principal = Depends(member), app: Bookd = Depends(_app)
):
    """Change plan. Casual applies at once (checkout null). Monthly and yearly answer with a Razorpay
    subscription, Lifetime with an order, for the app's checkout modal; the plan starts at
    /me/subscription/verify, and a subscription renews it each month or year until cancelled. A
    subscription to the plan you're on first charges when it ends, so you keep what's left of it."""
    if body.v is None:
        # A web tab still on the old bundle: its plan ids mean other plans now.
        raise BookdError(409, "plan_refused", "bookd has new plans. Reload the page to see them.", "reload")
    if body.v == 2 and body.term in RECURRING_TERMS and sells(body.tier, body.term):
        # A bundle that opens orders only: monthly and yearly plans are subscriptions now.
        raise BookdError(409, "plan_refused", "Monthly and yearly plans now renew by themselves. Reload the page to see them.", "reload")
    app.ensure(p.sub)
    try:
        reader, checkout = billing.change_tier(app, p.sub, body.tier, body.term)
    except PaymentUnavailable:
        raise _payments_down()
    except PlanRefused as exc:
        raise BookdError(409, "plan_refused", str(exc), exc.reason)
    except ValueError as exc:
        raise BookdError(400, "invalid_body", str(exc))
    return {**_me(p, reader), "checkout": checkout}


@router.post(
    "/me/subscription/verify",
    response_model=s.Me,
    responses={400: {"model": s.ApiError}, 500: {"model": s.ApiError}},
)
def verify_payment(
    body: s.PaymentProofIn, p: Principal = Depends(member), app: Bookd = Depends(_app)
):
    """What Razorpay Checkout's handler returned, for an order or a subscription: checks the
    signature, then grants the plan. A subscription Razorpay hasn't activated yet comes back
    unchanged: its webhook grants the plan moments later."""
    try:
        reader = billing.confirm(
            app,
            p.sub,
            body.razorpay_order_id,
            body.razorpay_payment_id,
            body.razorpay_signature,
            body.razorpay_subscription_id,
        )
    except PaymentRejected as exc:
        raise BookdError(400, "payment_rejected", str(exc))
    except OrderRefused as exc:
        raise BookdError(409, "refused", str(exc), exc.reason)
    except PaymentUnavailable:
        raise _payments_down()
    return _me(p, reader)


@router.delete(
    "/me/subscription",
    response_model=s.Me,
    responses={409: {"model": s.ApiError}, 500: {"model": s.ApiError}},
)
def cancel_subscription(p: Principal = Depends(member), app: Bookd = Depends(_app)):
    """Stop the member's plan renewing. It runs until renews_at, then moves to Casual. 409
    not_renewing when nothing renews it. Choosing the plan again subscribes again."""
    try:
        reader = billing.cancel(app, p.sub)
    except PaymentUnavailable:
        raise _payments_down()
    except PlanRefused as exc:
        raise BookdError(409, "plan_refused", str(exc), exc.reason)
    return _me(p, reader)


@router.post("/razorpay/webhook", include_in_schema=False)
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str = Header(default=""),
    app: Bookd = Depends(_app),
):
    """Razorpay's webhooks: subscription renewals, failed charges and cancellations, and order.paid
    for Lifetime. Signed with RAZORPAY_WEBHOOK_SECRET; Razorpay retries anything but a 2xx."""
    body = await request.body()
    try:
        await run_in_threadpool(billing.webhook, app, body, x_razorpay_signature)
    except PaymentRejected:
        raise BookdError(400, "bad_signature", "That webhook isn't signed by Razorpay.")
    except PaymentUnavailable:
        log.exception("Razorpay webhook not applied")
        raise _payments_down()
    return {"ok": True}
