"""Public profiles, author mode, follows, blocks, snippets, comments and reports.

- A reader profile (Library, reading now, reviews, year in review) is private until the member
  makes it public; that, like author mode, needs a confirmed 18+.
- Author mode is a creator section on the same profile: pen name, bio, links, followers and
  snippets. Only authors can be followed. The follower count is public, the list only to the author.
- Snippets are short text updates. Any signed-in member may comment unless the author turned
  comments off for that snippet, blocked them, or an admin paused comments everywhere.
- There are no direct messages.

Members are told apart by username in the API; their Auth0 `sub` never leaves drexapi.
"""

import re
from datetime import date, datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5

from application.accounts import get_accounts_app
from application.bookd import queries, reviews
from infrastructure.persistence import accounts as accounts_store
from infrastructure.persistence.bookd import get_progress_store, get_reader_store, get_review_store
from infrastructure.persistence.bookd_social import (
	get_block_store,
	get_comment_store,
	get_flag_store,
	get_follow_store,
	get_report_store,
	get_snippet_store,
)

PEN_NAME_MAX = 60
BIO_MAX = 500
LINKS_MAX = 5
LINK_MAX = 200
SNIPPET_MAX = 1000
WORKING_TITLE_MAX = 120
COMMENT_MAX = 1000
REPORT_NOTE_MAX = 1000
REPORT_REASONS = ("spam", "harassment", "sexual", "hate", "violence", "self_harm", "impersonation", "other")
REPORT_KINDS = ("snippet", "comment", "profile")
ADULT_AGE = 18

_LINK = re.compile(r"^https?://[^\s<>\"']+$")


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


class SocialInvalid(ValueError):
	"""Bad input: too long, a bad link, a book that isn't in the catalog."""


class SocialNotFound(LookupError):
	pass


class SocialForbidden(Exception):
	def __init__(self, reason: str, message: str):
		super().__init__(message)
		self.reason = reason


# --- people ---


def person(sub: str) -> dict:
	"""How a member appears to others: names they chose for their drexapi profile, never their
	email (Auth0's `name` often is one)."""
	profile = get_accounts_app().get_by_sub(sub) or {}
	username = profile.get("username") or None
	names = [profile.get("display_name"), username]
	return {
		"name": next((n for n in names if n and "@" not in n), None) or "Reader",
		"username": username,
		"avatar_url": profile.get("avatar_url") or None,
	}


def member_id(sub: str) -> str:
	"""A member's public id where a username won't do (e.g. removing someone from a family)."""
	return str(uuid5(NAMESPACE_URL, f"/bookd/members/{sub}"))


def sub_for_username(username: str) -> str | None:
	doc = accounts_store.get_profile_store().get_by_username(username)
	return doc["sub"] if doc else None


def is_adult(birth_date: date, today: date | None = None) -> bool:
	today = today or date.today()
	if birth_date > today or birth_date.year < today.year - 130:
		raise SocialInvalid("That birth date doesn't look right.")
	years = today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day))
	return years >= ADULT_AGE


# --- input ---


def clean(text: str, limit: int, what: str, required: bool = True) -> str:
	out = reviews.clean_text(text or "")
	if required and not out:
		raise SocialInvalid(f"Write something in the {what}.")
	if len(out) > limit:
		raise SocialInvalid(f"The {what} can be at most {limit} characters.")
	return out


def clean_links(links: list[str]) -> list[str]:
	out = []
	for link in links:
		link = link.strip()
		if not link:
			continue
		if len(link) > LINK_MAX or not _LINK.match(link):
			raise SocialInvalid(f"{link[:60]!r} isn't a web link (http:// or https://).")
		if link not in out:
			out.append(link)
	if len(out) > LINKS_MAX:
		raise SocialInvalid(f"Add at most {LINKS_MAX} links.")
	return out


def author_fields(pen_name: str, bio: str, links: list[str], fallback_name: str) -> tuple[str, str, list[str]]:
	pen = clean(pen_name, PEN_NAME_MAX, "pen name", required=False) or fallback_name
	return pen, clean(bio, BIO_MAX, "bio", required=False), clean_links(links)


# --- authors ---


def _author_on(reader: dict | None) -> bool:
	return bool(reader and (reader.get("author") or {}).get("enabled"))


def author_reader(username: str) -> tuple[str, dict]:
	"""(sub, reader doc) of an author with author mode on; raises SocialNotFound."""
	sub = sub_for_username(username)
	reader = get_reader_store().get_by_sub(sub) if sub else None
	if not sub or not _author_on(reader):
		raise SocialNotFound("No author goes by that name.")
	return sub, reader  # type: ignore[return-value]


def _author_card(sub: str, reader: dict | None) -> dict:
	author = (reader or {}).get("author") or {}
	p = person(sub)
	return {**p, "pen_name": author.get("pen_name") or p["name"]}


def author_section(sub: str, reader: dict, viewer: str | None) -> dict:
	author = reader.get("author") or {}
	follows = get_follow_store()
	return {
		"enabled": bool(author.get("enabled")),
		"pen_name": author.get("pen_name") or person(sub)["name"],
		"bio": author.get("bio", ""),
		"links": author.get("links", []),
		"since": author.get("since"),
		"followers": follows.count_followers(sub),
		"snippets": get_snippet_store().count_by_author(sub),
		"following": bool(viewer) and viewer != sub and follows.is_following(viewer, sub),
		# the author blocked the viewer: no following or commenting
		"blocked": bool(viewer) and viewer != sub and get_block_store().is_blocked(sub, viewer),
	}


# --- profiles ---

PROFILE_LIBRARY = 24
PROFILE_READING = 12
PROFILE_REVIEWS = 10


def reader_section(sub: str, reader: dict) -> dict:
	by_slug = queries._books_by_slug()

	def shown(slug: str) -> dict | None:
		b = by_slug.get(slug)
		return b if b and not b.get("disabled") else None

	library = [queries.card(b) for i in reader.get("my_list", []) if (b := shown(i["book"]))]
	reading = []
	for p in get_progress_store().recent(sub, PROFILE_READING * 2):
		b = shown(p["book"])
		if b:
			reading.append({**queries.card(b), "progress": queries.progress_doc(p, b.get("chapter_count", 0))})
	store = get_review_store()
	revs = [
		{**reviews.public(d, None), "book": queries.card(b)}
		for d in store.by_sub(sub, 0, PROFILE_REVIEWS * 2)
		if (b := shown(d["book"]))
	]
	return {
		"library": library[:PROFILE_LIBRARY],
		"library_count": len(library),
		"reading_now": reading[:PROFILE_READING],
		"reviews": revs[:PROFILE_REVIEWS],
		"review_count": store.count_by_sub(sub),
	}


def profile(username: str, viewer: str | None) -> dict:
	"""A member's public page. Raises SocialNotFound unless it is public, they are an author, or
	the viewer is them."""
	sub = sub_for_username(username)
	reader = get_reader_store().get_by_sub(sub) if sub else None
	if not sub or not reader:
		raise SocialNotFound("There's no profile here.")
	me = viewer == sub
	public = bool(reader.get("profile_public"))
	author_on = _author_on(reader)
	if not (public or author_on or me):
		raise SocialNotFound("There's no profile here.")
	return {
		"person": person(sub),
		"is_me": me,
		"joined_at": reader["created_at"],
		"profile_public": public,
		"reader": reader_section(sub, reader) if public or me else None,
		"author": author_section(sub, reader, viewer) if author_on or (me and reader.get("author")) else None,
	}


def profile_sub(username: str, viewer: str | None) -> tuple[str, dict]:
	"""(sub, reader) for a profile whose reader section the viewer may see."""
	sub = sub_for_username(username)
	reader = get_reader_store().get_by_sub(sub) if sub else None
	if not sub or not reader or not (reader.get("profile_public") or viewer == sub):
		raise SocialNotFound("There's no profile here.")
	return sub, reader


# --- follows and blocks ---


def follow(viewer: str, username: str) -> dict:
	sub, reader = author_reader(username)
	if sub == viewer:
		raise SocialInvalid("You can't follow yourself.")
	if get_block_store().is_blocked(sub, viewer):
		raise SocialForbidden("blocked", "You can't follow this author.")
	get_follow_store().follow(viewer, sub)
	return author_section(sub, reader, viewer)


def unfollow(viewer: str, username: str) -> dict:
	sub = sub_for_username(username)
	if sub:
		get_follow_store().unfollow(viewer, sub)
	reader = get_reader_store().get_by_sub(sub) if sub else None
	if not sub or not reader or not reader.get("author"):
		raise SocialNotFound("No author goes by that name.")
	return author_section(sub, reader, viewer)


def _people(rows: list[dict], key: str) -> list[dict]:
	readers = get_reader_store().get_many_by_sub([r[key] for r in rows])
	return [{**_author_card(r[key], readers.get(r[key])), "since": r["at"]} for r in rows]


def following(viewer: str, offset: int, limit: int) -> dict:
	follows = get_follow_store()
	rows = follows.following(viewer, offset, limit + 1)
	readers = get_reader_store().get_many_by_sub([r["author"] for r in rows])
	shown = [r for r in rows[:limit] if _author_on(readers.get(r["author"]))]
	return {
		"total": follows.count_following(viewer),
		"people": _people(shown, "author"),
		"next_offset": offset + limit if len(rows) > limit else None,
	}


def followers(author: str, offset: int, limit: int) -> dict:
	follows = get_follow_store()
	rows = follows.followers(author, offset, limit + 1)
	return {
		"total": follows.count_followers(author),
		"people": [{**person(r["follower"]), "pen_name": None, "since": r["at"]} for r in rows[:limit]],
		"next_offset": offset + limit if len(rows) > limit else None,
	}


def block(viewer: str, username: str) -> None:
	sub = sub_for_username(username)
	if not sub:
		raise SocialNotFound("No member goes by that name.")
	if sub == viewer:
		raise SocialInvalid("You can't block yourself.")
	get_block_store().block(viewer, sub)
	# A block also ends their follow of you.
	get_follow_store().unfollow(sub, viewer)


def unblock(viewer: str, username: str) -> None:
	sub = sub_for_username(username)
	if sub:
		get_block_store().unblock(viewer, sub)


def blocked(viewer: str, offset: int, limit: int) -> dict:
	rows = get_block_store().blocked_by(viewer, offset, limit + 1)
	return {
		"total": len(rows[:limit]) + offset if len(rows) <= limit else None,
		"people": [{**person(r["blocked"]), "pen_name": None, "since": r["at"]} for r in rows[:limit]],
		"next_offset": offset + limit if len(rows) > limit else None,
	}


# --- snippets ---


def _snippet_doc(d: dict, viewer: str | None, authors: dict[str, dict]) -> dict:
	book = queries.card_of(d["book"]) if d.get("book") else None
	return {
		"id": d["id"],
		"text": d["text"],
		"working_title": d.get("working_title") or None,
		"book": book,
		"comments_open": bool(d.get("comments_open", True)),
		"comment_count": max(0, int(d.get("comment_count", 0))),
		"created_at": d["created_at"],
		"edited_at": d.get("edited_at"),
		"author": authors.get(d["author"]) or _author_card(d["author"], None),
		"mine": viewer == d["author"],
	}


def _authors_of(rows: list[dict]) -> dict[str, dict]:
	subs = list({d["author"] for d in rows})
	readers = get_reader_store().get_many_by_sub(subs)
	return {s: _author_card(s, readers.get(s)) for s in subs}


def _visible_snippet(sid: str, viewer: str | None) -> dict:
	d = get_snippet_store().get(sid)
	if not d or d.get("removed"):
		raise SocialNotFound("That snippet isn't here.")
	if d["author"] != viewer and not _author_on(get_reader_store().get_by_sub(d["author"])):
		raise SocialNotFound("That snippet isn't here.")
	return d


def create_snippet(author: str, reader: dict, text: str, working_title: str, book: str | None, comments_open: bool) -> dict:
	if not _author_on(reader):
		raise SocialForbidden("author_mode_off", "Turn on author mode to post snippets.")
	text = clean(text, SNIPPET_MAX, "snippet")
	title = clean(working_title, WORKING_TITLE_MAX, "working title", required=False)
	if book and not queries.book_exists(book):
		raise SocialInvalid("That book isn't in the catalog.")
	d = get_snippet_store().add({
		"author": author, "text": text, "working_title": title, "book": book or None,
		"comments_open": comments_open,
	})
	return _snippet_doc(d, author, _authors_of([d]))


def update_snippet(author: str, sid: str, text: str | None, working_title: str | None, comments_open: bool | None) -> dict:
	store = get_snippet_store()
	d = store.get(sid)
	if not d or d["author"] != author or d.get("removed"):
		raise SocialNotFound("That snippet isn't here.")
	fields: dict = {}
	if text is not None:
		fields["text"] = clean(text, SNIPPET_MAX, "snippet")
	if working_title is not None:
		fields["working_title"] = clean(working_title, WORKING_TITLE_MAX, "working title", required=False)
	if comments_open is not None:
		fields["comments_open"] = comments_open
	if "text" in fields or "working_title" in fields:
		fields["edited_at"] = _now()
	if fields:
		d = store.update(sid, fields) or d
	return _snippet_doc(d, author, _authors_of([d]))


def delete_snippet(author: str, sid: str) -> None:
	store = get_snippet_store()
	d = store.get(sid)
	if not d or d["author"] != author:
		raise SocialNotFound("That snippet isn't here.")
	get_comment_store().delete_for_snippets([sid])
	store.delete(sid)


def snippet(sid: str, viewer: str | None) -> dict:
	d = _visible_snippet(sid, viewer)
	return _snippet_doc(d, viewer, _authors_of([d]))


def author_snippets(username: str, viewer: str | None, offset: int, limit: int) -> dict:
	sub, _ = author_reader(username)
	rows = get_snippet_store().by_author(sub, offset, limit + 1)
	authors = _authors_of(rows[:1])
	return {
		"snippets": [_snippet_doc(d, viewer, authors) for d in rows[:limit]],
		"next_offset": offset + limit if len(rows) > limit else None,
	}


def feed(viewer: str, before: str | None, limit: int) -> dict:
	"""Snippets from the authors the viewer follows, newest first. Page with `before` (the last
	snippet's created_at)."""
	subs = [r["author"] for r in get_follow_store().following(viewer)]
	readers = get_reader_store().get_many_by_sub(subs)
	live = [s for s in subs if _author_on(readers.get(s))]
	rows = get_snippet_store().feed(live, before, limit + 1)
	authors = {s: _author_card(s, readers.get(s)) for s in {d["author"] for d in rows}}
	shown = rows[:limit]
	return {
		"snippets": [_snippet_doc(d, viewer, authors) for d in shown],
		"next_before": shown[-1]["created_at"] if len(rows) > limit and shown else None,
	}


# --- comments ---


def comments_enabled() -> bool:
	return bool(get_flag_store().get("comments_enabled", True))


def _comment_doc(c: dict, viewer: str | None, snippet_author: str) -> dict:
	commenter = c.get("commenter") or {}
	return {
		"id": c["id"],
		"text": c["text"],
		"created_at": c["created_at"],
		"commenter": {
			"name": commenter.get("name") or "Reader",
			"username": commenter.get("username"),
			"avatar_url": commenter.get("avatar_url"),
		},
		"mine": viewer == c["sub"],
		"can_delete": viewer is not None and viewer in (c["sub"], snippet_author),
	}


def comments(sid: str, viewer: str | None, offset: int, limit: int) -> dict:
	d = _visible_snippet(sid, viewer)
	rows = get_comment_store().for_snippet(sid, offset, limit + 1)
	return {
		"comments": [_comment_doc(c, viewer, d["author"]) for c in rows[:limit]],
		"next_offset": offset + limit if len(rows) > limit else None,
		"comments_open": bool(d.get("comments_open", True)) and comments_enabled(),
	}


def add_comment(viewer: str, sid: str, text: str) -> dict:
	if not comments_enabled():
		raise SocialForbidden("comments_paused", "Comments are paused for now.")
	d = _visible_snippet(sid, viewer)
	if not d.get("comments_open", True):
		raise SocialForbidden("comments_closed", "The author turned comments off for this snippet.")
	if get_block_store().is_blocked(d["author"], viewer):
		raise SocialForbidden("blocked", "You can't comment on this author's snippets.")
	text = clean(text, COMMENT_MAX, "comment")
	who = person(viewer)
	c = get_comment_store().add({"snippet": sid, "snippet_author": d["author"], "sub": viewer, "commenter": who, "text": text})
	get_snippet_store().add_comments(sid, 1)
	# Their name or picture may have changed since their other comments.
	get_comment_store().set_commenter(viewer, who)
	return _comment_doc(c, viewer, d["author"])


def delete_comment(viewer: str, cid: str) -> None:
	store = get_comment_store()
	c = store.get(cid)
	if not c or viewer not in (c["sub"], c["snippet_author"]):
		raise SocialNotFound("That comment isn't here.")
	store.delete(cid)
	if not c.get("removed"):
		get_snippet_store().add_comments(c["snippet"], -1)


# --- reports and moderation ---


def report(viewer: str, kind: str, target: str, reason: str, note: str) -> None:
	if kind not in REPORT_KINDS or reason not in REPORT_REASONS:
		raise SocialInvalid("Pick what you're reporting and why.")
	target_sub = None
	if kind == "snippet":
		d = get_snippet_store().get(target)
		if not d or d.get("removed"):
			raise SocialNotFound("That snippet isn't here.")
		target_sub = d["author"]
	elif kind == "comment":
		c = get_comment_store().get(target)
		if not c or c.get("removed"):
			raise SocialNotFound("That comment isn't here.")
		target_sub = c["sub"]
	else:
		target_sub = sub_for_username(target)
		if not target_sub:
			raise SocialNotFound("There's no profile here.")
	if target_sub == viewer:
		raise SocialInvalid("You can't report yourself.")
	get_report_store().add({
		"kind": kind, "target": target, "target_sub": target_sub, "reporter": viewer,
		"reason": reason, "note": clean(note, REPORT_NOTE_MAX, "note", required=False),
	})


def _report_content(r: dict) -> dict | None:
	"""What was reported, as it is now, for the admin queue."""
	if r["kind"] == "snippet":
		d = get_snippet_store().get(r["target"])
		return {"text": d["text"], "by": person(d["author"]), "removed": bool(d.get("removed"))} if d else None
	if r["kind"] == "comment":
		c = get_comment_store().get(r["target"])
		return {"text": c["text"], "by": person(c["sub"]), "removed": bool(c.get("removed"))} if c else None
	reader = get_reader_store().get_by_sub(r["target_sub"]) if r.get("target_sub") else None
	if not reader:
		return None
	author = reader.get("author") or {}
	text = "\n".join(x for x in (author.get("pen_name"), author.get("bio")) if x)
	return {"text": text, "by": person(r["target_sub"]), "removed": not _author_on(reader) and not reader.get("profile_public")}


def _admin_report(r: dict) -> dict:
	return {
		"id": r["id"], "kind": r["kind"], "target": r["target"], "reason": r["reason"],
		"note": r.get("note", ""), "status": r["status"], "created_at": r["created_at"],
		"resolved_at": r.get("resolved_at"), "content": _report_content(r),
	}


def admin_reports(status: str | None, offset: int, limit: int) -> dict:
	rows, total = get_report_store().page(status, offset, limit)
	return {
		"total": total,
		"open": get_report_store().open_count(),
		"reports": [_admin_report(r) for r in rows],
		"next_offset": offset + limit if offset + limit < total else None,
	}


def resolve_report(app, rid: str, action: str) -> dict:
	"""`remove` takes the content down (a snippet or comment; for a profile, turns off author mode
	and makes it private) and closes every open report of it; `dismiss` closes this report."""
	store = get_report_store()
	r = store.get(rid)
	if not r:
		raise SocialNotFound("That report isn't here.")
	if action == "dismiss":
		return _admin_report(store.resolve(rid, "dismissed") or r)
	if r["kind"] == "snippet":
		d = get_snippet_store().get(r["target"])
		if d and not d.get("removed"):
			get_snippet_store().update(r["target"], {"removed": True})
	elif r["kind"] == "comment":
		c = get_comment_store().get(r["target"])
		if c and not c.get("removed"):
			get_comment_store().set_removed(r["target"])
			get_snippet_store().add_comments(c["snippet"], -1)
	elif r.get("target_sub"):
		app.disable_author(r["target_sub"])
		app.set_profile_public(r["target_sub"], False)
	store.resolve_target(r["kind"], r["target"], "removed")
	return _admin_report(store.get(rid) or r)


def settings() -> dict:
	return {"comments_enabled": comments_enabled()}


def set_settings(comments_on: bool | None) -> dict:
	if comments_on is not None:
		get_flag_store().set("comments_enabled", bool(comments_on))
	return settings()


def is_new_member(reader: dict, hours: int = 24) -> bool:
	"""Joined bookd in the last `hours`: such members get tighter comment limits."""
	try:
		joined = datetime.fromisoformat(reader["created_at"])
	except (KeyError, ValueError):
		return False
	return datetime.now(timezone.utc) - joined < timedelta(hours=hours)


def own_author_doc(reader: dict) -> dict | None:
	"""The member's own author settings, for /me."""
	a = reader.get("author")
	if not a:
		return None
	return {"enabled": bool(a.get("enabled")), "pen_name": a.get("pen_name"), "bio": a.get("bio", ""), "links": a.get("links", []), "since": a.get("since")}

