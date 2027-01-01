"""The studio's writing tools under /bookd/studio: goals, the outline, the notebook, chapter versions,
deleted chapters, words written by day, and the manuscript as a file. For the author alone; shares
studio.py's rules on who that is."""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from api.bookd.router import PREFIX, rate_limit
from api.bookd.schemas import ApiError, Ok
from api.bookd.schemas import planner as pl
from api.bookd.schemas import studio as s
from api.bookd.studio import _STUDIO, _error, _writes, author
from api.deps import Principal
from application.bookd import planner, studio

_ERR = {"model": ApiError}
_BOOK = "/manuscripts/{mid}"
_CHAPTER = "/manuscripts/{mid}/chapters/{cid}"

router = APIRouter(prefix=f"{PREFIX}/studio", tags=["bookd studio"])


@router.get("/progress", response_model=pl.WritingProgress, responses={404: _ERR})
def progress(
	days: int = Query(default=30, ge=7, le=371),
	book: str | None = Query(default=None, max_length=64, description="One of the author's books; all of them when absent"),
	today: str | None = Query(default=None, max_length=10, description="The author's own date, YYYY-MM-DD"),
	p: Principal = Depends(author),
):
	"""Words written each day, the streak they make, and how long the work was as it grew."""
	try:
		return planner.progress(p.sub, days, book, today)
	except _STUDIO as exc:
		raise _error(exc)


@router.put("/goal", response_model=Ok, responses={400: _ERR})
def set_daily_goal(body: pl.DailyGoalIn, p: Principal = Depends(author)):
	"""The words the author means to write a day, across their books; null for none."""
	_writes(p)
	try:
		planner.set_daily(p.sub, body.words)
	except _STUDIO as exc:
		raise _error(exc)
	return {"ok": True}


@router.get(f"{_BOOK}/plan", response_model=pl.BookPlan, responses={404: _ERR})
def plan(mid: str, p: Principal = Depends(author)):
	"""The book's goal, its outline, its notebook, and the chapters deleted lately."""
	try:
		return planner.plan(p.sub, mid)
	except _STUDIO as exc:
		raise _error(exc)


@router.put(f"{_BOOK}/goal", response_model=pl.BookPlan, responses={400: _ERR, 404: _ERR})
def set_goal(mid: str, body: pl.BookGoalIn, p: Principal = Depends(author)):
	_writes(p)
	try:
		return planner.set_goal(p.sub, mid, body.words, body.due)
	except _STUDIO as exc:
		raise _error(exc)


@router.patch(f"{_CHAPTER}/plan", response_model=pl.ChapterPlan, responses={400: _ERR, 404: _ERR})
def set_chapter_plan(mid: str, cid: str, body: pl.ChapterPlanIn, p: Principal = Depends(author)):
	"""The chapter's synopsis, stage and notes. Works while the book is in review."""
	_writes(p)
	try:
		return planner.set_chapter(p.sub, mid, cid, body.model_dump(exclude_unset=True))
	except _STUDIO as exc:
		raise _error(exc)


# --- the notebook ---


@router.put(f"{_BOOK}/notes/{{nid}}", response_model=pl.StoryNote, responses={400: _ERR, 404: _ERR, 409: _ERR})
def put_note(mid: str, nid: str, body: pl.StoryNoteIn, p: Principal = Depends(author)):
	"""Make or replace a note about a character or a place, or a note of any kind. The app makes the id."""
	_writes(p)
	try:
		return planner.put_note(p.sub, mid, nid, body.kind, body.name, body.about, body.text)
	except _STUDIO as exc:
		raise _error(exc)


@router.delete(f"{_BOOK}/notes/{{nid}}", response_model=Ok, responses={404: _ERR})
def delete_note(mid: str, nid: str, p: Principal = Depends(author)):
	_writes(p)
	try:
		planner.delete_note(p.sub, mid, nid)
	except _STUDIO as exc:
		raise _error(exc)
	return {"ok": True}


# --- versions ---


@router.get(f"{_CHAPTER}/versions", response_model=pl.ChapterVersions, responses={404: _ERR})
def versions(mid: str, cid: str, p: Principal = Depends(author)):
	"""Earlier versions of the chapter, newest first: ones bookd kept as it was edited, and ones the
	author named."""
	try:
		return {"versions": planner.versions(p.sub, mid, cid)}
	except _STUDIO as exc:
		raise _error(exc)


@router.post(f"{_CHAPTER}/versions", response_model=pl.ChapterVersions, responses={400: _ERR, 404: _ERR, 409: _ERR})
def name_version(mid: str, cid: str, body: pl.VersionIn, p: Principal = Depends(author)):
	"""Keep the chapter as it is now, under a name."""
	_writes(p)
	try:
		return {"versions": planner.name_version(p.sub, mid, cid, body.label)}
	except _STUDIO as exc:
		raise _error(exc)


@router.get(f"{_CHAPTER}/versions/{{vid}}", response_model=pl.VersionText, responses={404: _ERR})
def version(mid: str, cid: str, vid: str, p: Principal = Depends(author)):
	try:
		return planner.version(p.sub, mid, cid, vid)
	except _STUDIO as exc:
		raise _error(exc)


@router.delete(f"{_CHAPTER}/versions/{{vid}}", response_model=pl.ChapterVersions, responses={404: _ERR})
def delete_version(mid: str, cid: str, vid: str, p: Principal = Depends(author)):
	_writes(p)
	try:
		return {"versions": planner.delete_version(p.sub, mid, cid, vid)}
	except _STUDIO as exc:
		raise _error(exc)


@router.post(f"{_CHAPTER}/versions/{{vid}}/restore", response_model=s.Chapter, responses={400: _ERR, 404: _ERR, 409: _ERR})
def restore_version(mid: str, cid: str, vid: str, p: Principal = Depends(author)):
	"""Put this version's text back in the chapter. The text it replaces is kept as a version."""
	_writes(p)
	try:
		return planner.restore_version(p.sub, mid, cid, vid)
	except _STUDIO as exc:
		raise _error(exc)


@router.post(f"{_BOOK}/deleted/{{vid}}/restore", response_model=s.Manuscript, responses={400: _ERR, 404: _ERR, 409: _ERR})
def restore_deleted(mid: str, vid: str, p: Principal = Depends(author)):
	"""Bring back a chapter deleted in the last 30 days, after the others, with its outline."""
	_writes(p)
	try:
		return planner.restore_deleted(p.sub, mid, vid)
	except _STUDIO as exc:
		raise _error(exc)


# --- the whole book ---


@router.get(f"{_BOOK}/text", response_model=pl.BookText, responses={404: _ERR, 429: _ERR})
def text(mid: str, p: Principal = Depends(author)):
	"""Every chapter's text in one answer, for finding and replacing words across the book."""
	rate_limit("studio-text", f"sub:{p.sub}", 120, 3600)
	try:
		return {"chapters": studio.whole_text(p.sub, mid)}
	except _STUDIO as exc:
		raise _error(exc)


_FILES = {
	"epub": "application/epub+zip",
	"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
	"txt": "text/plain; charset=utf-8",
}


@router.get(
	f"{_BOOK}/export",
	responses={200: {"content": {t.split(";")[0]: {} for t in _FILES.values()}}, 404: _ERR, 429: _ERR},
)
def export(
	mid: str,
	format: str = Query(default="docx", pattern="^(epub|docx|txt)$"),
	p: Principal = Depends(author),
):
	"""The whole manuscript as it is now: an EPUB, a Word file laid out for editors, or plain text."""
	rate_limit("studio-export", f"sub:{p.sub}", 30, 3600)
	try:
		data, name = studio.export(p.sub, mid, format)
	except _STUDIO as exc:
		raise _error(exc)
	return Response(
		data,
		media_type=_FILES[format],
		headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "private, no-store"},
	)

