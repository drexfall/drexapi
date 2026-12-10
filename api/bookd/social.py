"""/bookd: public profiles, author mode, follows, blocks, snippets, comments, reports, lends,
families and the year in review. Shares the error shape, auth and rate limits of router.py."""

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, Query, Request

from api.bookd import schemas as s
from api.bookd.router import PREFIX, BookdError, _app, _me, maybe_member, member, open_book, rate_limit
from api.deps import Principal
from application.bookd import sharing, social, year
from application.bookd.service import AdultRequired, Bookd

router = APIRouter(prefix=PREFIX, tags=["bookd social"])

_ERR = {"model": s.ApiError}


def _social_error(exc: Exception) -> BookdError:
	if isinstance(exc, social.SocialNotFound):
		return BookdError(404, "not_found", str(exc))
	if isinstance(exc, social.SocialForbidden):
		return BookdError(403, "forbidden", str(exc), exc.reason)
	if isinstance(exc, sharing.SharingRefused):
		code = "not_found" if exc.status == 404 else "refused"
		return BookdError(exc.status, code, str(exc), exc.reason)
	return BookdError(400, "invalid_body", str(exc))


_SOCIAL = (social.SocialInvalid, social.SocialNotFound, social.SocialForbidden, sharing.SharingRefused)


def _adult(app: Bookd, sub: str, reader: dict, birth_date: date | None) -> None:
	"""Confirm 18+ from a birth date unless already confirmed. 400 without one, 403 under 18.
	Only the confirmation is stored."""
	if reader.get("adult_confirmed_at"):
		return
	if birth_date is None:
		raise BookdError(400, "birth_date_required", "Tell us your birth date: this is for people 18 and over.")
	try:
		ok = social.is_adult(birth_date)
	except social.SocialInvalid as exc:
		raise BookdError(400, "invalid_body", str(exc))
	if not ok:
		raise BookdError(403, "under_18", "Public profiles and author mode are for people 18 and over.", "under_18")
	app.confirm_adult(sub)


# --- the member's own profile settings ---


@router.put("/me/profile", response_model=s.Me, responses={400: _ERR, 403: _ERR})
def set_profile(body: s.ProfileIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Make the reader profile (Library, reading now, reviews, year in review) public or private.
	Public needs a confirmed 18+: send birthDate the first time."""
	rate_limit("profile", f"sub:{p.sub}", 30, 3600)
	reader = app.ensure(p.sub)
	if body.public:
		_adult(app, p.sub, reader, body.birth_date)
	try:
		reader = app.set_profile_public(p.sub, body.public)
	except AdultRequired:
		raise BookdError(403, "under_18", "Public profiles are for people 18 and over.", "under_18")
	return _me(p, reader)


@router.post("/me/author", response_model=s.Me, responses={400: _ERR, 403: _ERR})
def enable_author(body: s.AuthorIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Turn on author mode (18+; birthDate the first time). Turning it back on brings back the
	snippets and followers from before."""
	rate_limit("profile", f"sub:{p.sub}", 30, 3600)
	reader = app.ensure(p.sub)
	_adult(app, p.sub, reader, body.birth_date)
	try:
		pen, bio, links = social.author_fields(body.pen_name, body.bio, body.links, social.person(p.sub)["name"])
		reader = app.enable_author(p.sub, pen, bio, links)
	except social.SocialInvalid as exc:
		raise _social_error(exc)
	except AdultRequired:
		raise BookdError(403, "under_18", "Author mode is for people 18 and over.", "under_18")
	return _me(p, reader)


@router.patch("/me/author", response_model=s.Me, responses={400: _ERR, 409: _ERR})
def update_author(body: s.AuthorIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	rate_limit("profile", f"sub:{p.sub}", 30, 3600)
	reader = app.ensure(p.sub)
	if not (reader.get("author") or {}).get("enabled"):
		raise BookdError(409, "author_mode_off", "Turn on author mode first.")
	try:
		pen, bio, links = social.author_fields(body.pen_name, body.bio, body.links, social.person(p.sub)["name"])
	except social.SocialInvalid as exc:
		raise _social_error(exc)
	return _me(p, app.update_author(p.sub, pen, bio, links))


@router.delete("/me/author", response_model=s.Me)
def disable_author(p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Hide the author section, snippets and follow button. Nothing is deleted."""
	app.ensure(p.sub)
	return _me(p, app.disable_author(p.sub))


# --- public profiles ---


@router.get("/profiles/{username}", response_model=s.PublicProfile, responses={404: _ERR})
def profile(username: str, p: Principal | None = Depends(maybe_member)):
	"""A member's page: their reader profile if public, their author section with author mode."""
	try:
		return social.profile(username, p.sub if p else None)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.get("/profiles/{username}/year/{y}", response_model=s.YearInReview, responses={404: _ERR})
def profile_year(username: str, y: int, p: Principal | None = Depends(maybe_member)):
	"""Their year in review, if their reader profile is public (or it's theirs)."""
	_check_year(y)
	try:
		sub, reader = social.profile_sub(username, p.sub if p else None)
	except _SOCIAL as exc:
		raise _social_error(exc)
	return year.year_in_review(sub, reader, y)


@router.get("/me/year/{y}", response_model=s.YearInReview, responses={400: _ERR})
def my_year(y: int, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	_check_year(y)
	return year.year_in_review(p.sub, app.ensure(p.sub), y)


def _check_year(y: int) -> None:
	if not 2000 <= y <= datetime.now(timezone.utc).year:
		raise BookdError(400, "bad_year", "Pick a year from 2000 to this one.")


# --- follows and blocks ---


@router.put("/authors/{username}/follow", response_model=s.AuthorSection, responses={400: _ERR, 403: _ERR, 404: _ERR})
def follow(username: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	rate_limit("follow", f"sub:{p.sub}", 100, 3600)
	app.ensure(p.sub)
	try:
		return social.follow(p.sub, username)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.delete("/authors/{username}/follow", response_model=s.AuthorSection, responses={404: _ERR})
def unfollow(username: str, p: Principal = Depends(member)):
	rate_limit("follow", f"sub:{p.sub}", 100, 3600)
	try:
		return social.unfollow(p.sub, username)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.get("/me/following", response_model=s.People)
def following(
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=50, ge=1, le=100),
	p: Principal = Depends(member),
):
	return social.following(p.sub, offset, limit)


@router.get("/me/followers", response_model=s.People, responses={409: _ERR})
def followers(
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=50, ge=1, le=100),
	p: Principal = Depends(member),
	app: Bookd = Depends(_app),
):
	"""Who follows the member. Only they see this list; others see the count."""
	if not app.ensure(p.sub).get("author"):
		raise BookdError(409, "author_mode_off", "Followers come with author mode.")
	return social.followers(p.sub, offset, limit)


@router.put("/me/blocks/{username}", response_model=s.Ok, responses={400: _ERR, 404: _ERR})
def block(username: str, p: Principal = Depends(member)):
	"""They can no longer follow you or comment on your snippets, and stop following you."""
	rate_limit("block", f"sub:{p.sub}", 60, 3600)
	try:
		social.block(p.sub, username)
	except _SOCIAL as exc:
		raise _social_error(exc)
	return {"ok": True}


@router.delete("/me/blocks/{username}", response_model=s.Ok)
def unblock(username: str, p: Principal = Depends(member)):
	social.unblock(p.sub, username)
	return {"ok": True}


@router.get("/me/blocks", response_model=s.People)
def blocks(
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=50, ge=1, le=100),
	p: Principal = Depends(member),
):
	return social.blocked(p.sub, offset, limit)


# --- snippets ---


@router.get("/authors/{username}/snippets", response_model=s.Snippets, responses={404: _ERR})
def author_snippets(
	username: str,
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=20, ge=1, le=50),
	p: Principal | None = Depends(maybe_member),
):
	try:
		return social.author_snippets(username, p.sub if p else None, offset, limit)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.get("/feed", response_model=s.Feed)
def feed(
	before: str | None = Query(default=None, max_length=40),
	limit: int = Query(default=20, ge=1, le=50),
	p: Principal = Depends(member),
):
	"""Snippets from the authors the member follows, newest first."""
	return social.feed(p.sub, before, limit)


@router.post("/me/snippets", response_model=s.Snippet, responses={400: _ERR, 403: _ERR, 429: _ERR})
def create_snippet(body: s.SnippetIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Post a text update (author mode). 10 a day."""
	rate_limit("snippet", f"sub:{p.sub}", 10, 86_400)
	try:
		return social.create_snippet(p.sub, app.ensure(p.sub), body.text, body.working_title, body.book, body.comments_open)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.get("/snippets/{sid}", response_model=s.Snippet, responses={404: _ERR})
def get_snippet(sid: str, p: Principal | None = Depends(maybe_member)):
	try:
		return social.snippet(sid, p.sub if p else None)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.patch("/me/snippets/{sid}", response_model=s.Snippet, responses={400: _ERR, 404: _ERR})
def update_snippet(sid: str, body: s.SnippetPatch, p: Principal = Depends(member)):
	rate_limit("snippet_edit", f"sub:{p.sub}", 60, 3600)
	try:
		return social.update_snippet(p.sub, sid, body.text, body.working_title, body.comments_open)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.delete("/me/snippets/{sid}", response_model=s.Ok, responses={404: _ERR})
def delete_snippet(sid: str, p: Principal = Depends(member)):
	"""Deletes the snippet and its comments."""
	try:
		social.delete_snippet(p.sub, sid)
	except _SOCIAL as exc:
		raise _social_error(exc)
	return {"ok": True}


# --- comments ---


@router.get("/snippets/{sid}/comments", response_model=s.Comments, responses={404: _ERR})
def comments(
	sid: str,
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=30, ge=1, le=100),
	p: Principal | None = Depends(maybe_member),
):
	"""Oldest first."""
	try:
		return social.comments(sid, p.sub if p else None, offset, limit)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.post("/snippets/{sid}/comments", response_model=s.Comment, responses={400: _ERR, 403: _ERR, 404: _ERR, 429: _ERR})
def add_comment(sid: str, body: s.CommentIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""One every 20 seconds; 60 an hour, 10 an hour in a member's first day."""
	reader = app.ensure(p.sub)
	rate_limit("comment_burst", f"sub:{p.sub}", 1, 20)
	rate_limit("comment", f"sub:{p.sub}", 10 if social.is_new_member(reader) else 60, 3600)
	try:
		return social.add_comment(p.sub, sid, body.text)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.delete("/comments/{cid}", response_model=s.Ok, responses={404: _ERR})
def delete_comment(cid: str, p: Principal = Depends(member)):
	"""By whoever wrote it, or the author of the snippet it's on."""
	try:
		social.delete_comment(p.sub, cid)
	except _SOCIAL as exc:
		raise _social_error(exc)
	return {"ok": True}


# --- reports ---


@router.post("/reports", response_model=s.Ok, responses={400: _ERR, 404: _ERR, 429: _ERR})
def report(body: s.ReportIn, p: Principal = Depends(member)):
	"""Report a snippet, comment or profile to the admins. 20 an hour."""
	rate_limit("report", f"sub:{p.sub}", 20, 3600)
	try:
		social.report(p.sub, body.kind, body.target, body.reason, body.note)
	except _SOCIAL as exc:
		raise _social_error(exc)
	return {"ok": True}


# --- lends ---


@router.post("/me/lends", response_model=s.Lend, responses={403: _ERR, 404: _ERR, 429: _ERR})
def create_lend(body: s.LendIn, request: Request, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Lend a book: the answer's id makes the link. Navy lends 1 book a month, Gold 3."""
	rate_limit("lend", f"sub:{p.sub}", 20, 3600)
	open_book(body.book, request, p)
	try:
		return sharing.create_lend(p.sub, app.ensure(p.sub), body.book)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.get("/me/lends", response_model=s.Lends)
def my_lends(
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=20, ge=1, le=50),
	p: Principal = Depends(member),
	app: Bookd = Depends(_app),
):
	return sharing.my_lends(p.sub, app.ensure(p.sub), offset, limit)


@router.get("/lends/{lid}", response_model=s.Lend, responses={404: _ERR})
def get_lend(lid: str, p: Principal | None = Depends(maybe_member)):
	"""What a lend link holds, for its landing page; no sign-in needed to look."""
	try:
		return sharing.get_lend(lid, p.sub if p else None)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.post("/lends/{lid}/claim", response_model=s.Lend, responses={400: _ERR, 404: _ERR, 409: _ERR, 410: _ERR})
def claim_lend(lid: str, request: Request, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Open the lent book in full for 14 days. The first member to claim it gets it."""
	rate_limit("lend_claim", f"sub:{p.sub}", 30, 3600)
	try:
		lend = sharing.get_lend(lid, p.sub)
		if lend["book"]:
			open_book(lend["book"]["slug"], request, p)
		return sharing.claim_lend(p.sub, app.ensure(p.sub), lid)
	except _SOCIAL as exc:
		raise _social_error(exc)


# --- family ---


@router.get("/me/family", response_model=s.Family)
def my_family(p: Principal = Depends(member), app: Bookd = Depends(_app)):
	return sharing.family(p.sub, app.ensure(p.sub))


@router.post("/me/family/code", response_model=s.Family, responses={403: _ERR})
def rotate_family_code(p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""A new invite code (the payer only); the old one stops working."""
	rate_limit("family", f"sub:{p.sub}", 20, 3600)
	try:
		return sharing.rotate_code(p.sub, app.ensure(p.sub))
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.post("/family/join", response_model=s.Family, responses={400: _ERR, 404: _ERR, 409: _ERR})
def join_family(body: s.FamilyJoinIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	rate_limit("family", f"sub:{p.sub}", 20, 3600)
	try:
		return sharing.join(p.sub, app.ensure(p.sub), body.code)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.delete("/me/family/membership", response_model=s.Family)
def leave_family(p: Principal = Depends(member), app: Bookd = Depends(_app)):
	return sharing.leave(p.sub, app.ensure(p.sub))


@router.delete("/me/family/members/{mid}", response_model=s.Family, responses={403: _ERR, 404: _ERR})
def remove_family_member(mid: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	try:
		return sharing.remove_member(p.sub, app.ensure(p.sub), mid)
	except _SOCIAL as exc:
		raise _social_error(exc)
