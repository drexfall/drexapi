"""/bookd/studio: the author studio, for members with author mode on who aren't family children; and
/bookd/admin/manuscripts, where admins review what authors send. Shares the error shape, auth and
rate limits of router.py."""

import re

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from api.bookd.admin import require_admin
from api.bookd.router import PREFIX, BookdError, _app, member, rate_limit
from api.bookd.schemas import ApiError, Ok
from api.bookd.schemas import studio as s
from api.deps import Principal
from application.bookd import admin_log, earnings, social, studio
from application.bookd.service import Bookd

_ERR = {"model": ApiError}
_COVER_ID = re.compile(r"^[a-f0-9]{32}-[a-f0-9]{16}\.(jpg|png|webp)$")
_IMAGE_ID = _COVER_ID


def _error(exc: Exception) -> BookdError:
	if isinstance(exc, studio.StudioNotFound):
		return BookdError(404, "not_found", str(exc))
	if isinstance(exc, studio.StudioConflict):
		return BookdError(409, exc.reason, str(exc))
	return BookdError(400, "invalid_body", str(exc))


_STUDIO = (studio.StudioInvalid, studio.StudioNotFound, studio.StudioConflict)


def author(p: Principal = Depends(member), app: Bookd = Depends(_app)) -> Principal:
	"""A member with author mode on. A family child gets 403 child, whatever their author mode."""
	if social.is_child(p.sub):
		raise BookdError(403, "forbidden", "The studio isn't open to child accounts.", "child")
	reader = app.ensure(p.sub)
	if not (reader.get("author") or {}).get("enabled"):
		raise BookdError(409, "author_mode_off", "Turn on author mode to use the studio.")
	return p


def _writes(p: Principal) -> None:
	# Chapter autosave is the busiest caller: one save every few seconds of typing.
	rate_limit("studio", f"sub:{p.sub}", 1200, 3600)


router = APIRouter(prefix=f"{PREFIX}/studio", tags=["bookd studio"])


@router.get("", response_model=s.Studio)
def dashboard(p: Principal = Depends(author)):
	"""The author's books with their status and, once published, 30 days of readers."""
	return {**studio.dashboard(p.sub), "earnings": earnings.has_page(p.sub)}


@router.get("/insights", response_model=s.StudioInsights, responses={400: _ERR, 404: _ERR})
def insights(
	days: int = Query(30, description="7, 30, 90 or 365; past 90 the series counts by week"),
	book: str | None = Query(None, max_length=64, description="One of the author's books; all of them when absent"),
	p: Principal = Depends(author),
):
	"""Readers' activity on the author's books over a period, for the Insights page."""
	try:
		return studio.insights(p.sub, days, book)
	except _STUDIO as exc:
		raise _error(exc)


@router.post("/manuscripts", response_model=s.Manuscript, responses={400: _ERR, 409: _ERR})
def create(body: s.ManuscriptIn, p: Principal = Depends(author)):
	"""A new book: empty, or with the chapters of a manuscript file the app has read."""
	rate_limit("studio-import", f"sub:{p.sub}", 30, 3600)
	try:
		return studio.create(p.sub, body.title, body.language, [c.model_dump() for c in body.chapters])
	except _STUDIO as exc:
		raise _error(exc)


@router.get("/manuscripts/{mid}", response_model=s.Manuscript, responses={404: _ERR})
def get(mid: str, p: Principal = Depends(author)):
	try:
		return studio.get(p.sub, mid)
	except _STUDIO as exc:
		raise _error(exc)


@router.patch("/manuscripts/{mid}", response_model=s.Manuscript, responses={400: _ERR, 404: _ERR, 409: _ERR})
def update(mid: str, body: s.ManuscriptPatch, p: Principal = Depends(author)):
	_writes(p)
	try:
		return studio.update_details(p.sub, mid, body.model_dump(exclude_unset=True))
	except _STUDIO as exc:
		raise _error(exc)


@router.delete("/manuscripts/{mid}", response_model=Ok, responses={404: _ERR, 409: _ERR})
def delete(mid: str, p: Principal = Depends(author)):
	"""Deletes the manuscript, and the catalog book if it was ever published. Not while it's live."""
	try:
		studio.delete(p.sub, mid)
	except _STUDIO as exc:
		raise _error(exc)
	return {"ok": True}


@router.post("/manuscripts/{mid}/import", response_model=s.Manuscript, responses={400: _ERR, 404: _ERR, 409: _ERR})
def import_file(mid: str, body: s.ImportIn, p: Principal = Depends(author)):
	rate_limit("studio-import", f"sub:{p.sub}", 30, 3600)
	try:
		return studio.import_chapters(p.sub, mid, [c.model_dump() for c in body.chapters], body.replace)
	except _STUDIO as exc:
		raise _error(exc)


@router.put("/manuscripts/{mid}/order", response_model=s.Manuscript, responses={400: _ERR, 404: _ERR, 409: _ERR})
def reorder(mid: str, body: s.OrderIn, p: Principal = Depends(author)):
	_writes(p)
	try:
		return studio.reorder(p.sub, mid, body.chapter_ids)
	except _STUDIO as exc:
		raise _error(exc)


@router.post("/manuscripts/{mid}/chapters", response_model=s.Chapter, responses={400: _ERR, 404: _ERR, 409: _ERR})
def add_chapter(mid: str, body: s.NewChapterIn, p: Principal = Depends(author)):
	_writes(p)
	try:
		return studio.add_chapter(p.sub, mid, body.title, body.after)
	except _STUDIO as exc:
		raise _error(exc)


@router.get("/manuscripts/{mid}/chapters/{cid}", response_model=s.Chapter, responses={404: _ERR})
def get_chapter(mid: str, cid: str, p: Principal = Depends(author)):
	try:
		return studio.get_chapter(p.sub, mid, cid)
	except _STUDIO as exc:
		raise _error(exc)


@router.put("/manuscripts/{mid}/chapters/{cid}", response_model=s.Chapter, responses={400: _ERR, 404: _ERR, 409: _ERR})
def save_chapter(mid: str, cid: str, body: s.ChapterPatch, p: Principal = Depends(author)):
	"""Rename a chapter, replace its text (paragraphs and their format), or both."""
	_writes(p)
	fmt = [f.model_dump(exclude_none=True) if f else None for f in body.format] if body.format is not None else None
	try:
		return studio.save_chapter(p.sub, mid, cid, body.title, body.paragraphs, fmt, body.day)
	except _STUDIO as exc:
		raise _error(exc)


@router.put("/manuscripts/{mid}/chapters/{cid}/paper", response_model=s.Manuscript, responses={400: _ERR, 404: _ERR, 409: _ERR})
def set_chapter_paper(mid: str, cid: str, body: s.ChapterPaperIn, p: Principal = Depends(author)):
	"""The chapter's own page background, over the book's; null to follow the book's."""
	_writes(p)
	try:
		return studio.set_chapter_paper(p.sub, mid, cid, body.paper.model_dump() if body.paper else None)
	except _STUDIO as exc:
		raise _error(exc)


@router.put("/manuscripts/{mid}/chapters/{cid}/look", response_model=s.Manuscript, responses={400: _ERR, 404: _ERR, 409: _ERR})
def set_chapter_look(mid: str, cid: str, body: s.ChapterLookIn, p: Principal = Depends(author)):
	"""The chapter's own fonts and text colour, over the book's; null to follow the book's."""
	_writes(p)
	try:
		return studio.set_chapter_look(p.sub, mid, cid, body.look.model_dump() if body.look else None)
	except _STUDIO as exc:
		raise _error(exc)


@router.put("/manuscripts/{mid}/chapters/{cid}/target", response_model=s.Manuscript, responses={400: _ERR, 404: _ERR, 409: _ERR})
def set_chapter_target(mid: str, cid: str, body: s.ChapterTargetIn, p: Principal = Depends(author)):
	"""The chapter's word target, for the author's progress; null for none."""
	_writes(p)
	try:
		return studio.set_chapter_target(p.sub, mid, cid, body.target)
	except _STUDIO as exc:
		raise _error(exc)


@router.delete("/manuscripts/{mid}/chapters/{cid}", response_model=s.Manuscript, responses={404: _ERR, 409: _ERR})
def delete_chapter(mid: str, cid: str, p: Principal = Depends(author)):
	_writes(p)
	try:
		return studio.delete_chapter(p.sub, mid, cid)
	except _STUDIO as exc:
		raise _error(exc)


@router.put("/manuscripts/{mid}/cover", response_model=s.Manuscript, responses={400: _ERR, 404: _ERR, 409: _ERR, 500: _ERR})
def set_cover(mid: str, body: s.CoverIn, request: Request, p: Principal = Depends(author)):
	rate_limit("studio-cover", f"sub:{p.sub}", 30, 3600)
	try:
		return studio.set_cover(p.sub, mid, body.image, str(request.base_url))
	except _STUDIO as exc:
		raise _error(exc)
	except RuntimeError:
		raise BookdError(500, "upload_failed", "The cover didn't upload. Try again in a minute.")


@router.delete("/manuscripts/{mid}/cover", response_model=s.Manuscript, responses={404: _ERR, 409: _ERR})
def remove_cover(mid: str, p: Principal = Depends(author)):
	_writes(p)
	try:
		return studio.remove_cover(p.sub, mid)
	except _STUDIO as exc:
		raise _error(exc)


@router.post(
	"/manuscripts/{mid}/images", response_model=s.UploadedImage, responses={400: _ERR, 404: _ERR, 409: _ERR, 500: _ERR}
)
def upload_image(mid: str, body: s.ImageIn, request: Request, p: Principal = Depends(author)):
	"""A picture for the book: an illustration for a chapter, or a page background. Returns its URL
	and size; chapters and the page background refer to it by URL."""
	rate_limit("studio-image", f"sub:{p.sub}", 120, 3600)
	try:
		return studio.upload_image(p.sub, mid, body.image, str(request.base_url))
	except _STUDIO as exc:
		raise _error(exc)
	except RuntimeError:
		raise BookdError(500, "upload_failed", "The picture didn't upload. Try again in a minute.")


@router.post("/manuscripts/{mid}/submit", response_model=s.Manuscript, responses={400: _ERR, 404: _ERR, 409: _ERR})
def submit(mid: str, body: s.SubmitIn, p: Principal = Depends(author)):
	"""Send it to the bookd team. It can't be edited until they answer or it's withdrawn."""
	try:
		return studio.submit(p.sub, mid, body.rights_confirmed)
	except _STUDIO as exc:
		raise _error(exc)


@router.post("/manuscripts/{mid}/withdraw", response_model=s.Manuscript, responses={404: _ERR, 409: _ERR})
def withdraw(mid: str, p: Principal = Depends(author)):
	try:
		return studio.withdraw(p.sub, mid)
	except _STUDIO as exc:
		raise _error(exc)


@router.post("/manuscripts/{mid}/unpublish", response_model=s.Manuscript, responses={404: _ERR, 409: _ERR})
def unpublish(mid: str, p: Principal = Depends(author)):
	"""Take the book out of the catalog at once. It comes back through review."""
	try:
		return studio.unpublish(p.sub, mid)
	except _STUDIO as exc:
		raise _error(exc)


# Covers kept by drexapi when ImageKit isn't configured. Public: a published book's cover is.
@router.get("/covers/{cover_id}", responses={404: _ERR})
def cover(cover_id: str):
	doc = studio.cover_file(cover_id) if _COVER_ID.match(cover_id) else None
	if doc is None:
		raise BookdError(404, "not_found", "No such cover.")
	return Response(
		bytes(doc["data"]),
		media_type=doc["content_type"],
		headers={"Cache-Control": "public, max-age=31536000, immutable"},
	)


# Pictures in books, kept by drexapi when ImageKit isn't configured. Public, like covers: a published
# book's pages show them, and the ids can't be guessed.
@router.get("/images/{image_id}", responses={404: _ERR})
def image(image_id: str):
	doc = studio.image_file(image_id) if _IMAGE_ID.match(image_id) else None
	if doc is None:
		raise BookdError(404, "not_found", "No such picture.")
	return Response(
		bytes(doc["data"]),
		media_type=doc["content_type"],
		headers={"Cache-Control": "public, max-age=31536000, immutable"},
	)


# --- admins ---

admin_router = APIRouter(
	prefix=f"{PREFIX}/admin/manuscripts", tags=["bookd admin"], dependencies=[Depends(require_admin)]
)


@admin_router.get("", response_model=s.AdminManuscripts)
def review_queue(
	status_: str | None = Query(default="in_review", alias="status", pattern="^(in_review|changes_requested|published)$"),
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=50, ge=1, le=200),
):
	"""Books authors sent for review, oldest first; or those sent back or published. Drafts stay
	private to their author."""
	return studio.review_queue(status_, offset, limit)


@admin_router.get("/{mid}", response_model=s.AdminManuscript, responses={404: _ERR})
def admin_get(mid: str):
	try:
		return studio.admin_get(mid)
	except _STUDIO as exc:
		raise _error(exc)


@admin_router.get("/{mid}/chapters/{cid}", response_model=s.Chapter, responses={404: _ERR})
def admin_chapter(mid: str, cid: str):
	try:
		return studio.admin_chapter(mid, cid)
	except _STUDIO as exc:
		raise _error(exc)


@admin_router.post("/{mid}/approve", response_model=s.AdminManuscript, responses={404: _ERR, 409: _ERR})
def approve(mid: str, p: Principal = Depends(require_admin)):
	"""Publish it into the catalog as it is (replacing the version there). Takes effect at once."""
	try:
		out = studio.approve(mid)
	except _STUDIO as exc:
		raise _error(exc)
	admin_log.record(p.sub, "book_published", "book", out["slug"] or mid, out["title"])
	return out


@admin_router.post(
	"/{mid}/request-changes", response_model=s.AdminManuscript, responses={400: _ERR, 404: _ERR, 409: _ERR}
)
def request_changes(mid: str, body: s.ReviewNoteIn, p: Principal = Depends(require_admin)):
	"""Send it back to the author with a note on what to change."""
	try:
		out = studio.request_changes(mid, body.note)
	except _STUDIO as exc:
		raise _error(exc)
	admin_log.record(p.sub, "book_returned", "manuscript", mid, out["title"])
	return out

