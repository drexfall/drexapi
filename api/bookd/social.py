"""/bookd: the Feed and snippets, reactions, follows, blocks, comments, reports, public profiles,
author mode, families and the year in review; and the admins' suspend switch. Shares the error
shape, auth and rate limits of router.py."""

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, Query, Request

from api.bookd import schemas as s
from api.bookd.admin import require_admin
from api.bookd.router import PREFIX, BookdError, _app, _me, maybe_member, member, open_book, rate_limit
from api.bookd.schemas import sharing as sh
from api.bookd.schemas import social as ss
from api.deps import Principal
from application.bookd import admin_log, queries, sharing, social, year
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


def _no_child(sub: str, message: str) -> None:
	"""403 child: while someone is a family child, their profile stays private and author mode and
	the studio stay closed."""
	if social.is_child(sub):
		raise BookdError(403, "forbidden", message, "child")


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
	Public needs a confirmed 18+: send birthDate the first time. Not for family children."""
	rate_limit("profile", f"sub:{p.sub}", 30, 3600)
	reader = app.ensure(p.sub)
	if body.public:
		_no_child(p.sub, "Profiles stay private on child accounts.")
		_adult(app, p.sub, reader, body.birth_date)
	try:
		reader = app.set_profile_public(p.sub, body.public)
	except AdultRequired:
		raise BookdError(403, "under_18", "Public profiles are for people 18 and over.", "under_18")
	return _me(p, reader)


@router.post("/me/author", response_model=s.Me, responses={400: _ERR, 403: _ERR})
def enable_author(body: s.AuthorIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Turn on author mode (18+; birthDate the first time). Turning it back on brings back the
	author section from before. Not for family children."""
	rate_limit("profile", f"sub:{p.sub}", 30, 3600)
	_no_child(p.sub, "Author mode isn't open to child accounts.")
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
	"""Hide the author section. Nothing is deleted."""
	app.ensure(p.sub)
	return _me(p, app.disable_author(p.sub))


# --- public profiles ---


@router.get("/profiles/{username}", response_model=s.PublicProfile, responses={404: _ERR})
def profile(username: str, p: Principal | None = Depends(maybe_member)):
	"""A member's page, once they've posted, made their profile public or turned on author mode:
	follow counts, their reader profile if public, their author section with author mode."""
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


def _follow(username: str, p: Principal, app: Bookd) -> dict:
	rate_limit("follow", f"sub:{p.sub}", 100, 3600)
	app.ensure(p.sub)
	try:
		return social.follow(p.sub, username)
	except _SOCIAL as exc:
		raise _social_error(exc)


def _unfollow(username: str, p: Principal) -> dict:
	rate_limit("follow", f"sub:{p.sub}", 100, 3600)
	try:
		return social.unfollow(p.sub, username)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.put("/members/{username}/follow", response_model=ss.MemberSocial, responses={400: _ERR, 403: _ERR, 404: _ERR})
def follow(username: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Follow any member you can see. A child follows only their family."""
	return _follow(username, p, app)


@router.delete("/members/{username}/follow", response_model=ss.MemberSocial, responses={404: _ERR})
def unfollow(username: str, p: Principal = Depends(member)):
	return _unfollow(username, p)


@router.put("/authors/{username}/follow", response_model=ss.MemberSocial, responses={400: _ERR, 403: _ERR, 404: _ERR})
def follow_author(username: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Same as PUT /members/{username}/follow."""
	return _follow(username, p, app)


@router.delete("/authors/{username}/follow", response_model=ss.MemberSocial, responses={404: _ERR})
def unfollow_author(username: str, p: Principal = Depends(member)):
	"""Same as DELETE /members/{username}/follow."""
	return _unfollow(username, p)


@router.get("/me/following", response_model=s.People)
def following(
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=50, ge=1, le=100),
	p: Principal = Depends(member),
):
	return social.following(p.sub, offset, limit)


@router.get("/me/followers", response_model=s.People)
def followers(
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=50, ge=1, le=100),
	p: Principal = Depends(member),
):
	"""Who follows the member. Only they see this list; others see the count."""
	return social.followers(p.sub, offset, limit)


@router.put("/me/blocks/{username}", response_model=s.Ok, responses={400: _ERR, 404: _ERR})
def block(username: str, p: Principal = Depends(member)):
	"""Neither of you sees, follows, reacts to or comments on the other, and follows between you end."""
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


def _member_snippets(username: str, p: Principal | None, offset: int, limit: int) -> dict:
	try:
		return social.member_snippets(username, p.sub if p else None, offset, limit)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.get("/members/{username}/snippets", response_model=s.Snippets, responses={404: _ERR})
def member_snippets(
	username: str,
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=20, ge=1, le=50),
	p: Principal | None = Depends(maybe_member),
):
	"""A member's snippets, newest first, for viewers who can see them."""
	return _member_snippets(username, p, offset, limit)


@router.get("/authors/{username}/snippets", response_model=s.Snippets, responses={404: _ERR})
def author_snippets(
	username: str,
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=20, ge=1, le=50),
	p: Principal | None = Depends(maybe_member),
):
	"""Same as GET /members/{username}/snippets."""
	return _member_snippets(username, p, offset, limit)


@router.get("/features", response_model=ss.Features)
def features():
	"""Switches the admins flip for everyone, signed in or not. feedEnabled false: the feed, snippets,
	comments, reactions and follows answer 403 feed_off, and the app makes the Library home.
	layoutToggleEnabled true shows the web app's width button; off by default. narrationEnabled true: books come with their
	recorded audiobooks; off by default."""
	return social.features()


@router.get("/feed", response_model=ss.Feed, responses={400: _ERR, 403: _ERR})
def feed(
	scope: str | None = Query(default=None, pattern="^(following|everyone)$"),
	before: str | None = Query(default=None, max_length=40),
	limit: int = Query(default=20, ge=1, le=50),
	p: Principal | None = Depends(maybe_member),
):
	"""Snippets newest first. following: the people you follow, and you; everyone: every snippet you
	can see, and the only scope signed out. Without a scope: following once you follow someone. A
	child gets 403 parent_off; everyone gets 403 feed_off while the admins have the feed off."""
	try:
		return social.feed(p.sub if p else None, scope, before, limit)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.post("/me/snippets", response_model=s.Snippet, responses={400: _ERR, 403: _ERR, 429: _ERR})
def create_snippet(body: s.SnippetIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Post a snippet of up to 512 characters. 30 a day. Refusals (403) carry a reason: feed_off,
	suspended, parent_off or age_unconfirmed."""
	reader = app.ensure(p.sub)
	try:
		# A refused post shouldn't use up the day's posts.
		social.can_post(p.sub, reader)
		rate_limit("snippet", f"sub:{p.sub}", 30, 86_400)
		return social.create_snippet(p.sub, reader, body.text, body.working_title, body.book, body.comments_open)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.get("/snippets/{sid}", response_model=s.Snippet, responses={404: _ERR})
def get_snippet(sid: str, p: Principal | None = Depends(maybe_member)):
	try:
		return social.snippet(sid, p.sub if p else None)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.patch("/me/snippets/{sid}", response_model=s.Snippet, responses={400: _ERR, 403: _ERR, 404: _ERR})
def update_snippet(sid: str, body: s.SnippetPatch, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Edit a post. Reading and publishing updates can't be edited."""
	rate_limit("snippet_edit", f"sub:{p.sub}", 60, 3600)
	try:
		return social.update_snippet(p.sub, app.ensure(p.sub), sid, body.text, body.working_title, body.comments_open)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.delete("/me/snippets/{sid}", response_model=s.Ok, responses={404: _ERR})
def delete_snippet(sid: str, p: Principal = Depends(member)):
	"""Deletes the snippet with its comments and reactions. A reading or publishing update stays
	gone: it won't post again."""
	try:
		social.delete_snippet(p.sub, sid)
	except _SOCIAL as exc:
		raise _social_error(exc)
	return {"ok": True}


# --- reactions ---


@router.put("/books/{slug}/like", response_model=s.LikeState, responses={404: _ERR})
def like_book(slug: str, request: Request, p: Principal = Depends(member)):
	rate_limit("like", f"sub:{p.sub}", 300, 3600)
	open_book(slug, request, p)
	return social.like_book(p.sub, slug, True)


@router.delete("/books/{slug}/like", response_model=s.LikeState, responses={404: _ERR})
def unlike_book(slug: str, request: Request, p: Principal = Depends(member)):
	open_book(slug, request, p)
	return social.like_book(p.sub, slug, False)


@router.put("/snippets/{sid}/reaction", response_model=ss.ReactionState, responses={400: _ERR, 403: _ERR, 404: _ERR, 429: _ERR})
def react(sid: str, body: ss.ReactionIn, p: Principal = Depends(member)):
	"""Like or dislike a snippet (one or the other), or send null to take it back. 300 an hour."""
	rate_limit("reaction", f"sub:{p.sub}", 300, 3600)
	try:
		return social.set_reaction(p.sub, sid, body.value)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.put("/snippets/{sid}/like", response_model=s.LikeState, responses={403: _ERR, 404: _ERR, 429: _ERR})
def like_snippet(sid: str, p: Principal = Depends(member)):
	"""For older builds: PUT /snippets/{sid}/reaction with like."""
	rate_limit("reaction", f"sub:{p.sub}", 300, 3600)
	try:
		return social.like_snippet(p.sub, sid, True)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.delete("/snippets/{sid}/like", response_model=s.LikeState, responses={403: _ERR, 404: _ERR, 429: _ERR})
def unlike_snippet(sid: str, p: Principal = Depends(member)):
	"""For older builds: takes back a like (a dislike stays)."""
	rate_limit("reaction", f"sub:{p.sub}", 300, 3600)
	try:
		return social.like_snippet(p.sub, sid, False)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.get("/me/likes/books", response_model=s.LikedBooks)
def my_liked_books(
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=20, ge=1, le=50),
	p: Principal = Depends(member),
):
	return social.liked_books(p.sub, offset, limit)


@router.get("/me/likes/snippets", response_model=s.Snippets)
def my_liked_snippets(
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=20, ge=1, le=50),
	p: Principal = Depends(member),
):
	return social.liked_snippets(p.sub, offset, limit)


# --- comments ---


@router.get("/snippets/{sid}/comments", response_model=s.Comments, responses={404: _ERR})
def comments(
	sid: str,
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=30, ge=1, le=100),
	p: Principal | None = Depends(maybe_member),
):
	"""Oldest first, without comments by people you can't see."""
	try:
		return social.comments(sid, p.sub if p else None, offset, limit)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.post("/snippets/{sid}/comments", response_model=s.Comment, responses={400: _ERR, 403: _ERR, 404: _ERR, 429: _ERR})
def add_comment(sid: str, body: s.CommentIn, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Up to 512 characters. One every 20 seconds; 60 an hour, 10 an hour in a member's first day.
	Needs what posting needs (403 feed_off, suspended, parent_off or age_unconfirmed)."""
	reader = app.ensure(p.sub)
	rate_limit("comment_burst", f"sub:{p.sub}", 1, 20)
	rate_limit("comment", f"sub:{p.sub}", 10 if social.is_new_member(reader) else 60, 3600)
	try:
		return social.add_comment(p.sub, reader, sid, body.text)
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
	"""Report a snippet, comment, profile or book to the admins. 20 an hour."""
	rate_limit("report", f"sub:{p.sub}", 20, 3600)
	try:
		social.report(p.sub, body.kind, body.target, body.reason, body.note)
	except _SOCIAL as exc:
		raise _social_error(exc)
	return {"ok": True}


# --- lends ---


def _lending_ended() -> BookdError:
	return BookdError(
		410,
		"lending_ended",
		"Lending has ended. Books lent to you stay open until their time runs out.",
		"lending_ended",
	)


@router.post("/me/lends", response_model=s.Lend, responses={410: _ERR})
def create_lend(p: Principal = Depends(member)):
	"""Lending has ended: always 410 lending_ended."""
	raise _lending_ended()


@router.get("/me/lends", response_model=s.Lends, responses={410: _ERR})
def my_lends(p: Principal = Depends(member)):
	"""Lending has ended: always 410 lending_ended."""
	raise _lending_ended()


@router.get("/lends/{lid}", response_model=s.Lend, responses={404: _ERR})
def get_lend(lid: str, p: Principal | None = Depends(maybe_member)):
	"""What a lend link holds, for links already sent; no sign-in needed to look."""
	try:
		return sharing.get_lend(lid, p.sub if p else None)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.post("/lends/{lid}/claim", response_model=s.Lend, responses={410: _ERR})
def claim_lend(lid: str, p: Principal = Depends(member)):
	"""Lending has ended: always 410 lending_ended. Lends claimed before keep working until they expire."""
	raise _lending_ended()


# --- family ---


@router.get("/me/family", response_model=s.Family)
def my_family(p: Principal = Depends(member), app: Bookd = Depends(_app)):
	return sharing.family(p.sub, app.ensure(p.sub))


@router.patch("/me/family", response_model=s.Family, responses={400: _ERR, 403: _ERR, 409: _ERR})
def update_family(body: sh.FamilyPatch, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""The admin of a Duo or Family chooses how its members get books: they ask first (as it comes), add
	them by themselves, or neither. 409 market_off while the Marketplace is off."""
	rate_limit("family", f"sub:{p.sub}", 60, 3600)
	try:
		return sharing.set_member_books(p.sub, app.ensure(p.sub), body.member_books)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.post("/me/family/code", response_model=s.Family, responses={403: _ERR})
def rotate_family_code(p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""A new invite code (the owner only); the old one stops working."""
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


@router.delete("/me/family/membership", response_model=s.Family, responses={403: _ERR})
def leave_family(p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Leave the family you're in. A child gets 403 child: the owner removes them."""
	try:
		return sharing.leave(p.sub, app.ensure(p.sub))
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.patch("/me/family/members/{mid}", response_model=s.Family, responses={400: _ERR, 403: _ERR, 404: _ERR, 409: _ERR})
def update_family_member(mid: str, body: sh.FamilyMemberPatch, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""The owner marks a member as a child, or not, sets a child's switches, and makes someone a
	manager or a member. A member who confirmed they're 18 or over can't be a child (409 adult), and a
	child can't be a manager (409 child)."""
	rate_limit("family", f"sub:{p.sub}", 60, 3600)
	try:
		return sharing.update_member(
			p.sub, app.ensure(p.sub), mid, body.child, body.feed, body.post, body.approve_adds, body.role,
		)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.delete("/me/family/members/{mid}", response_model=s.Family, responses={403: _ERR, 404: _ERR})
def remove_family_member(mid: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	try:
		return sharing.remove_member(p.sub, app.ensure(p.sub), mid)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.get("/me/family/requests", response_model=sh.AddRequests)
def family_requests(p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Books members of the group asked for, waiting on its admin or a manager. Empty for anyone else."""
	return sharing.add_requests(p.sub, app.ensure(p.sub))


@router.post("/me/family/requests/{rid}/approve", response_model=sh.AddRequests, responses={403: _ERR, 404: _ERR, 409: _ERR})
def approve_family_request(rid: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Add the book to the Library of whoever asked, using one of the month's books (409 limit_reached
	when none are left). Returns the requests still waiting."""
	rate_limit("family", f"sub:{p.sub}", 60, 3600)
	try:
		return sharing.approve_request(p.sub, app.ensure(p.sub), rid)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.post("/me/family/requests/{rid}/deny", response_model=sh.AddRequests, responses={403: _ERR, 404: _ERR})
def deny_family_request(rid: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	rate_limit("family", f"sub:{p.sub}", 60, 3600)
	try:
		return sharing.deny_request(p.sub, app.ensure(p.sub), rid)
	except _SOCIAL as exc:
		raise _social_error(exc)


# --- shared books (Duo and Family) ---


@router.get("/me/shelf", response_model=sh.Shelf)
def my_shelf(p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Books you share with your Duo or Family, and books they share with you."""
	return sharing.shelf(p.sub, app.ensure(p.sub))


@router.put("/me/shelf/{slug}", response_model=sh.ShareState, responses={403: _ERR, 404: _ERR, 409: _ERR})
def share_book(slug: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Share a book from your Library with your Duo or Family: they read it in full without using
	their own books. 403 no_group outside a Duo or Family; 409 not_in_library."""
	rate_limit("shelf", f"sub:{p.sub}", 120, 3600)
	if not queries.book_exists(slug):
		raise BookdError(404, "not_found", "That book isn't in the catalog.")
	try:
		return sharing.share_book(p.sub, app.ensure(p.sub), slug, True)
	except _SOCIAL as exc:
		raise _social_error(exc)


@router.delete("/me/shelf/{slug}", response_model=sh.ShareState)
def unshare_book(slug: str, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Stop sharing a book with your Duo or Family."""
	rate_limit("shelf", f"sub:{p.sub}", 120, 3600)
	return sharing.share_book(p.sub, app.ensure(p.sub), slug, False)


# --- admins ---


@router.post(
	"/admin/members/{username}/suspend",
	response_model=ss.MemberSuspension,
	responses={404: _ERR},
	tags=["bookd admin"],
	dependencies=[Depends(require_admin)],
)
def suspend_member(username: str, p: Principal = Depends(require_admin)):
	"""Stop a member posting, commenting and following, and hide their snippets and comments. It
	lasts until an admin lifts it, through account deletion too."""
	try:
		out = social.suspend(username, True)
	except _SOCIAL as exc:
		raise _social_error(exc)
	admin_log.record(p.sub, "member_suspended", "member", username, username)
	return out


@router.delete(
	"/admin/members/{username}/suspend",
	response_model=ss.MemberSuspension,
	responses={404: _ERR},
	tags=["bookd admin"],
	dependencies=[Depends(require_admin)],
)
def lift_suspension(username: str, p: Principal = Depends(require_admin)):
	try:
		out = social.suspend(username, False)
	except _SOCIAL as exc:
		raise _social_error(exc)
	admin_log.record(p.sub, "member_lifted", "member", username, username)
	return out
