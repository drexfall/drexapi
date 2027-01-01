"""Snippets and the Feed, reactions, follows, blocks, comments, reports, profiles and author mode.

- Any member who has confirmed they're 18 or over can post a snippet of up to 512 characters. A
  family child posts only when the family's owner switched posting on. bookd also writes two kinds
  for members: "is reading" (they chose to share it, see reading_started) and "published a new
  book" (studio.approve).
- Anyone can follow anyone they can see. The Feed shows the people you follow and you, or everyone.
- A like and a dislike are one reaction per member and snippet. Both counts are public.
- can_see decides whose content and name show to whom: blocks hide both ways, deactivated and
  suspended members are hidden, and only a child's own family sees a child.
- A reader profile (Library, reading now, reviews, year in review) is private until the member
  makes it public; that, like author mode, needs a confirmed 18+ and isn't open to children.
- There are no direct messages.

Members are told apart by username in the API; their Auth0 `sub` never leaves drexapi.
"""

import re
from datetime import date, datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5

from application.accounts import get_accounts_app
from application.bookd import prices, queries, reviews
from infrastructure.persistence import accounts as accounts_store
from infrastructure.persistence.bookd import get_catalog_store, get_progress_store, get_reader_store, get_review_store
from infrastructure.persistence.bookd_market import get_market_store
from infrastructure.persistence.bookd_social import (
	get_add_request_store,
	get_block_store,
	get_comment_store,
	get_family_store,
	get_flag_store,
	get_follow_store,
	get_lend_store,
	get_library_prefs_store,
	get_like_store,
	get_report_store,
	get_shared_book_store,
	get_snippet_store,
	get_suspension_store,
)

PEN_NAME_MAX = 60
BIO_MAX = 500
LINKS_MAX = 5
LINK_MAX = 200
SNIPPET_MAX = 512
WORKING_TITLE_MAX = 120
COMMENT_MAX = 512
REPORT_NOTE_MAX = 1000
REPORT_REASONS = (
	"danger_person", "danger_children", "copyright",
	"spam", "harassment", "sexual", "hate", "violence", "self_harm", "impersonation", "other",
)
REPORT_KINDS = ("snippet", "comment", "profile", "book")
# A book can only be reported as dangerous to someone, dangerous to children, or in copyright.
BOOK_REPORT_REASONS = ("danger_person", "danger_children", "copyright")
ADULT_AGE = 18
STATUS_KINDS = ("reading", "published")
REACTIONS = ("like", "dislike")
FEED_SCOPES = ("following", "everyone")
# "is reading" statuses a member gets in a UTC day, at most
READING_PER_DAY = 3

_LINK = re.compile(r"^https?://[^\s<>\"']+$")


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


def _today() -> str:
	"""Midnight UTC today, as a timestamp to compare stored ones with."""
	return datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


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


def member_reader(username: str) -> tuple[str, dict]:
	"""(sub, reader doc) of a member who hasn't deactivated; raises SocialNotFound."""
	sub = sub_for_username(username)
	reader = get_reader_store().get_by_sub(sub) if sub else None
	if not sub or not reader or reader.get("deactivated_at"):
		raise SocialNotFound("No member goes by that name.")
	return sub, reader


def is_adult(birth_date: date, today: date | None = None) -> bool:
	today = today or date.today()
	if birth_date > today or birth_date.year < today.year - 130:
		raise SocialInvalid("That birth date doesn't look right.")
	years = today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day))
	return years >= ADULT_AGE


def is_suspended(sub: str) -> bool:
	return get_suspension_store().is_suspended(sub)


# --- children ---
# Child accounts never get the feed: no reading it, posting, commenting, reacting or following. The
# owner's one switch, approve_adds, lives on the child's membership doc (FamilyStore). sharing.py
# changes it; social only reads it, so this module never imports sharing.

CHILD_DEFAULTS = {"feed": False, "post": False, "approve_adds": True}


def controls_of(m: dict | None) -> dict | None:
	"""A membership's child switches {feed, post, approve_adds}; None unless it's a child's in a
	family. feed and post are always off (children have no feed); they stay in the shape for the
	app. approve_adds never set reads as on."""
	if not m or not m.get("family") or not m.get("child"):
		return None
	c = m.get("controls") or {}
	return {"feed": False, "post": False, "approve_adds": bool(c.get("approve_adds", True))}


def child_controls(sub: str) -> dict | None:
	return controls_of(get_family_store().membership(sub))


def is_child(sub: str) -> bool:
	return child_controls(sub) is not None


def feed_enabled() -> bool:
	"""The admins' switch for the whole feed (PUT /admin/settings). Off, nobody reads the feed,
	snippets or comments, posts, reacts or follows; nothing is deleted, and switching it back on
	brings it all back."""
	return bool(get_flag_store().get("feed_enabled", True))


def layout_toggle_enabled() -> bool:
	"""The admins' switch for the web app's width button, which lets a member widen pages past the
	centred column (PUT /admin/settings). Off, the default: no button, and every page fits the column."""
	return bool(get_flag_store().get("layout_toggle_enabled", False))


def narration_enabled() -> bool:
	"""The admins' switch for recorded audiobooks; it lives in queries, which every card goes through."""
	return queries.narration_enabled()


def _check_feed(sub: str | None) -> None:
	"""No feed for anyone, signed in or not, while the admins have it switched off (feed_off). Child
	accounts have no feed either: no reading it, reacting or following (parent_off)."""
	if not feed_enabled():
		raise SocialForbidden("feed_off", "The feed is switched off for now.")
	if sub is not None and child_controls(sub) is not None:
		raise SocialForbidden("parent_off", "The feed isn't part of child accounts.")


# --- who sees whom ---


class _Sight:
	"""Whose content and name one viewer may see, worked out once per request: the people they
	blocked or were blocked by, their family, and for each author looked at, whether that author is
	deactivated, suspended or a child outside the viewer's family."""

	def __init__(self, viewer: str | None):
		self.viewer = viewer
		m = get_family_store().membership(viewer) if viewer else None
		# the owner's sub of the family the viewer is in; an owner's own sub
		self.family = ((m or {}).get("family") or viewer) if viewer else None
		self.blocked = get_block_store().either(viewer) if viewer else set()
		self._ok: dict[str, bool] = {}

	def load(self, subs) -> None:
		"""Look up a batch of authors in three queries."""
		want = list({s for s in subs if s not in self._ok})
		if not want:
			return
		readers = get_reader_store().get_many_by_sub(want)
		members = get_family_store().memberships(want)
		suspended = get_suspension_store().among(want)
		for s in want:
			self._ok[s] = self._judge(s, readers.get(s), members.get(s), s in suspended)

	def _judge(self, sub: str, reader: dict | None, m: dict | None, suspended: bool) -> bool:
		if sub == self.viewer:
			return True
		if not reader or reader.get("deactivated_at") or suspended or sub in self.blocked:
			return False
		# A child's snippets and comments (from before they became one) show to nobody.
		return controls_of(m) is None

	def sees(self, sub: str) -> bool:
		if sub not in self._ok:
			self.load([sub])
		return self._ok[sub]

	def hidden(self) -> list[str]:
		"""Authors this viewer can't see, for a $nin: children, everyone blocked either way, and
		suspended members. Deactivated members' docs are hidden already."""
		out = set(self.blocked) | set(get_suspension_store().subs())
		out |= {child for child, _fam in get_family_store().children()}
		out.discard(self.viewer)
		return sorted(out)


def can_see(viewer: str | None, author: str) -> bool:
	"""Whether `author`'s snippets, comments and name may show to `viewer` (None: signed out).
	False when either blocked the other, when the author is deactivated or suspended, and for a
	child."""
	return _Sight(viewer).sees(author)


def can_post(sub: str, reader: dict) -> None:
	"""Raises SocialForbidden unless the member may post and comment. Reasons: feed_off (the admins
	switched the feed off for everyone), suspended (suspended or deactivated), parent_off (a child:
	children have no feed), age_unconfirmed (not a child and no confirmed 18+; the app asks for a
	birth date, then POST /me/age)."""
	if not feed_enabled():
		raise SocialForbidden("feed_off", "The feed is switched off for now.")
	if reader.get("deactivated_at") or is_suspended(sub):
		raise SocialForbidden("suspended", "You can't post or comment right now.")
	if child_controls(sub) is not None:
		raise SocialForbidden("parent_off", "Child accounts can't post or comment.")
	if not reader.get("adult_confirmed_at"):
		raise SocialForbidden("age_unconfirmed", "Confirm you're 18 or over to post.")


# --- input ---


def clean(text: str, limit: int, what: str, required: bool = True) -> str:
	"""Cleaned text, measured in code points (Python's len), the way the app's counter counts."""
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
	return bool(reader and not reader.get("deactivated_at") and (reader.get("author") or {}).get("enabled"))


def _author_card(sub: str, reader: dict | None) -> dict:
	"""A name card; the pen name only for members with author mode on."""
	p = person(sub)
	pen = (((reader or {}).get("author") or {}).get("pen_name") or p["name"]) if _author_on(reader) else None
	return {**p, "pen_name": pen}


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
		# the author blocked the viewer
		"blocked": bool(viewer) and viewer != sub and get_block_store().is_blocked(sub, viewer),
	}


def member_social(sub: str, viewer: str | None) -> dict:
	"""Follow counts and the viewer's ties to a member, for profiles and the follow routes."""
	follows, blocks = get_follow_store(), get_block_store()
	other = bool(viewer) and viewer != sub
	return {
		"followers": follows.count_followers(sub),
		"following": follows.count_following(sub),
		"snippets": get_snippet_store().count_by_author(sub),
		"is_following": other and follows.is_following(viewer, sub),  # type: ignore[arg-type]
		"blocked": other and blocks.is_blocked(viewer, sub),  # type: ignore[arg-type]
		"blocked_you": other and blocks.is_blocked(sub, viewer),  # type: ignore[arg-type]
		"child": is_child(sub),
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
	"""A member's page, for viewers who can see them, once they've posted, made their profile
	public or turned on author mode (or it's the viewer's own). `reader` needs a public profile,
	`author` needs author mode. Raises SocialNotFound otherwise."""
	sub = sub_for_username(username)
	reader = get_reader_store().get_by_sub(sub) if sub else None
	if not sub or not reader:
		raise SocialNotFound("There's no profile here.")
	me = viewer == sub
	if not me and not can_see(viewer, sub):
		raise SocialNotFound("There's no profile here.")
	# Deactivated members are hidden until they sign in again.
	public = bool(reader.get("profile_public")) and not reader.get("deactivated_at")
	author_on = _author_on(reader)
	social = member_social(sub, viewer)
	if not (me or public or author_on or social["snippets"]):
		raise SocialNotFound("There's no profile here.")
	return {
		"person": person(sub),
		"is_me": me,
		"joined_at": reader["created_at"],
		"profile_public": public,
		"reader": reader_section(sub, reader) if public or me else None,
		"author": author_section(sub, reader, viewer) if author_on or (me and reader.get("author")) else None,
		"social": social,
	}


def profile_sub(username: str, viewer: str | None) -> tuple[str, dict]:
	"""(sub, reader) for a profile whose reader section the viewer may see."""
	sub = sub_for_username(username)
	reader = get_reader_store().get_by_sub(sub) if sub else None
	if not sub or not reader or not ((reader.get("profile_public") and not reader.get("deactivated_at")) or viewer == sub):
		raise SocialNotFound("There's no profile here.")
	return sub, reader


# --- follows and blocks ---


def follow(viewer: str, username: str) -> dict:
	"""Follow any member who isn't the viewer, isn't deactivated, and can see and be seen by them.
	Children follow nobody, and nobody can follow a child."""
	sub, _ = member_reader(username)
	if sub == viewer:
		raise SocialInvalid("You can't follow yourself.")
	_check_feed(viewer)
	if is_suspended(viewer):
		raise SocialForbidden("suspended", "You can't follow anyone right now.")
	if get_block_store().between(viewer, sub):
		raise SocialForbidden("blocked", "You can't follow this member.")
	if not can_see(viewer, sub):
		raise SocialNotFound("No member goes by that name.")
	if not can_see(sub, viewer):
		raise SocialForbidden("family_only", "You can follow people in your family.")
	get_follow_store().follow(viewer, sub)
	return member_social(sub, viewer)


def unfollow(viewer: str, username: str) -> dict:
	sub = sub_for_username(username)
	if not sub:
		raise SocialNotFound("No member goes by that name.")
	get_follow_store().unfollow(viewer, sub)
	if not can_see(viewer, sub):
		raise SocialNotFound("No member goes by that name.")
	return member_social(sub, viewer)


def _people(rows: list[dict], key: str) -> list[dict]:
	readers = get_reader_store().get_many_by_sub([r[key] for r in rows])
	return [{**_author_card(r[key], readers.get(r[key])), "since": r["at"]} for r in rows]


def following(viewer: str, offset: int, limit: int) -> dict:
	"""Who the viewer follows, newest first, leaving out anyone they can't see now."""
	follows = get_follow_store()
	rows = follows.following(viewer, offset, limit + 1)
	sight = _Sight(viewer)
	sight.load(r["author"] for r in rows)
	return {
		"total": follows.count_following(viewer),
		"people": _people([r for r in rows[:limit] if sight.sees(r["author"])], "author"),
		"next_offset": offset + limit if len(rows) > limit else None,
	}


def followers(sub: str, offset: int, limit: int) -> dict:
	"""Who follows the member, newest first, leaving out anyone they can't see now."""
	follows = get_follow_store()
	rows = follows.followers(sub, offset, limit + 1)
	sight = _Sight(sub)
	sight.load(r["follower"] for r in rows)
	return {
		"total": follows.count_followers(sub),
		"people": _people([r for r in rows[:limit] if sight.sees(r["follower"])], "follower"),
		"next_offset": offset + limit if len(rows) > limit else None,
	}


def block(viewer: str, username: str) -> None:
	sub = sub_for_username(username)
	if not sub:
		raise SocialNotFound("No member goes by that name.")
	if sub == viewer:
		raise SocialInvalid("You can't block yourself.")
	get_block_store().block(viewer, sub)
	# A block ends any follow between you, both ways.
	follows = get_follow_store()
	follows.unfollow(sub, viewer)
	follows.unfollow(viewer, sub)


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


def _book_on(slug: str) -> bool:
	"""In the catalog and switched on, read fresh rather than from the card cache."""
	b = get_catalog_store().book(slug)
	return bool(b and not b.get("disabled"))


def _live_card(slug: str | None) -> dict | None:
	"""A snippet's book card, while the book is in the catalog and switched on."""
	b = queries._books_by_slug().get(slug) if slug else None
	return queries.card(b) if b and not b.get("disabled") else None


def _snippet_doc(d: dict, viewer: str | None, author: dict, reaction: str | None) -> dict:
	return {
		"id": d["id"],
		"kind": d.get("kind") or "post",
		"text": d.get("text") or "",
		"working_title": d.get("working_title") or None,
		"book": _live_card(d.get("book")),
		"comments_open": bool(d.get("comments_open", True)),
		"comment_count": max(0, int(d.get("comment_count", 0))),
		"like_count": max(0, int(d.get("like_count", 0))),
		"dislike_count": max(0, int(d.get("dislike_count", 0))),
		"reaction": reaction,
		# older builds read this
		"liked": reaction == "like",
		"created_at": d["created_at"],
		"edited_at": d.get("edited_at"),
		"author": author,
		"mine": viewer == d["author"],
	}


def _snippet_docs(rows: list[dict], viewer: str | None) -> list[dict]:
	"""Response docs for a page: the authors' readers and the viewer's reactions in one query each."""
	subs = list({d["author"] for d in rows})
	readers = get_reader_store().get_many_by_sub(subs)
	authors = {s: _author_card(s, readers.get(s)) for s in subs}
	mine = get_like_store().reactions(viewer, "snippet", [d["id"] for d in rows]) if viewer else {}
	return [_snippet_doc(d, viewer, authors[d["author"]], mine.get(d["id"])) for d in rows]


def _visible_snippet(sid: str, viewer: str | None, sight: _Sight | None = None) -> dict:
	d = get_snippet_store().get(sid)
	if not d or d.get("removed") or d.get("hidden") or not (sight or _Sight(viewer)).sees(d["author"]):
		raise SocialNotFound("That snippet isn't here.")
	return d


def create_snippet(author: str, reader: dict, text: str, working_title: str, book: str | None, comments_open: bool) -> dict:
	can_post(author, reader)
	text = clean(text, SNIPPET_MAX, "snippet")
	title = clean(working_title, WORKING_TITLE_MAX, "working title", required=False)
	if book and not _book_on(book):
		raise SocialInvalid("That book isn't in the catalog.")
	d = get_snippet_store().add({
		"author": author, "kind": "post", "text": text, "working_title": title, "book": book or None,
		"comments_open": comments_open,
	})
	return _snippet_docs([d], author)[0]


def update_snippet(
	author: str, reader: dict, sid: str, text: str | None, working_title: str | None, comments_open: bool | None,
) -> dict:
	"""Edit a post. Text that comes back unchanged passes, so a post from before the 512 limit can
	still have its comments switched. Statuses can't be edited."""
	store = get_snippet_store()
	d = store.get(sid)
	if not d or d["author"] != author or d.get("removed"):
		raise SocialNotFound("That snippet isn't here.")
	if (d.get("kind") or "post") != "post":
		raise SocialInvalid("Reading and publishing updates can't be edited.")
	fields: dict = {}
	if text is not None and reviews.clean_text(text) != d["text"]:
		fields["text"] = clean(text, SNIPPET_MAX, "snippet")
	if working_title is not None and reviews.clean_text(working_title) != (d.get("working_title") or ""):
		fields["working_title"] = clean(working_title, WORKING_TITLE_MAX, "working title", required=False)
	if fields:
		can_post(author, reader)
		fields["edited_at"] = _now()
	if comments_open is not None:
		fields["comments_open"] = comments_open
	if fields:
		d = store.update(sid, fields) or d
	return _snippet_docs([d], author)[0]


def delete_snippet(author: str, sid: str) -> None:
	"""A post goes for good. A status stays as a removed doc, so it can't post again."""
	store = get_snippet_store()
	d = store.get(sid)
	if not d or d["author"] != author:
		raise SocialNotFound("That snippet isn't here.")
	get_comment_store().delete_for_snippets([sid])
	get_like_store().delete_target("snippet", sid)
	if (d.get("kind") or "post") == "post":
		store.delete(sid)
	else:
		store.update(sid, {"removed": True, "comment_count": 0, "like_count": 0, "dislike_count": 0})


def snippet(sid: str, viewer: str | None) -> dict:
	# A shared link is still the feed: closed while it's switched off, and children only have the Library.
	_check_feed(viewer)
	d = _visible_snippet(sid, viewer)
	return _snippet_docs([d], viewer)[0]


def member_snippets(username: str, viewer: str | None, offset: int, limit: int) -> dict:
	"""A member's snippets, newest first, for viewers who can see them. Not for children, nor while
	the feed is switched off."""
	_check_feed(viewer)
	sub, _ = member_reader(username)
	if not can_see(viewer, sub):
		raise SocialNotFound("No member goes by that name.")
	rows = get_snippet_store().by_author(sub, offset, limit + 1)
	return {
		"snippets": _snippet_docs(rows[:limit], viewer),
		"next_offset": offset + limit if len(rows) > limit else None,
	}


# --- statuses ---


def status_id(kind: str, sub: str, slug: str) -> str:
	"""One id per status: a member reads a book once, a book is published once."""
	return f"reading:{member_id(sub)}:{slug}" if kind == "reading" else f"published:{slug}"


def post_status(kind: str, sub: str, book: str) -> bool:
	"""Write a status snippet for `sub` about `book` unless it exists (deleted ones too, so a
	deleted status stays gone). Its text is empty: the app writes the sentence. Statuses skip the
	post rate limit. True when it posted."""
	if kind not in STATUS_KINDS:
		raise ValueError(f"not a status kind: {kind}")
	doc = get_snippet_store().add_once({
		"id": status_id(kind, sub, book), "author": sub, "kind": kind, "text": "", "working_title": "",
		"book": book, "comments_open": True,
	})
	return doc is not None


def reading_started(sub: str, reader: dict, slug: str) -> None:
	"""Post "is reading" when a member saves their first place in a book. The caller (PUT
	/me/progress) decides the request counts; this applies the member's own rules: they chose to
	share it, they're a confirmed adult and not a child, they aren't suspended or deactivated, the
	book is a switched-on catalog book, and they haven't had READING_PER_DAY statuses today."""
	if reader.get("share_reading") is not True:
		return
	if reader.get("deactivated_at") or not reader.get("adult_confirmed_at"):
		return
	if is_child(sub) or is_suspended(sub):
		return
	if slug.startswith("local-") or not _book_on(slug):
		return
	store = get_snippet_store()
	if store.get(status_id("reading", sub, slug)) is not None:
		return
	if store.count_since(sub, "reading", _today()) >= READING_PER_DAY:
		return
	post_status("reading", sub, slug)


# --- the feed ---


def feed(viewer: str | None, scope: str | None, before: str | None, limit: int) -> dict:
	"""Snippets newest first. following: the people the viewer follows, and the viewer; everyone:
	every snippet they can see. Without a scope it's following when they follow someone. Signed out
	it's always everyone. Page with `before` (the last snippet's created_at). Refused while the
	admins have the feed switched off (feed_off), and to children (parent_off)."""
	if scope is not None and scope not in FEED_SCOPES:
		raise SocialInvalid("Pick following or everyone.")
	_check_feed(viewer)
	follows = get_follow_store()
	if viewer is None:
		scope = "everyone"
	elif scope is None:
		scope = "following" if follows.count_following(viewer) else "everyone"
	sight = _Sight(viewer)
	store = get_snippet_store()
	if scope == "following":
		subs = [viewer, *(r["author"] for r in follows.following(viewer))]  # type: ignore[arg-type]
		sight.load(subs)
		rows = store.feed([s for s in subs if sight.sees(s)], before, limit + 1)
	else:
		rows = store.timeline(sight.hidden(), before, limit + 1)
	shown = rows[:limit]
	return {
		"snippets": _snippet_docs(shown, viewer),
		"next_before": shown[-1]["created_at"] if len(rows) > limit and shown else None,
		"scope": scope,
	}


# --- reactions ---


def like_book(sub: str, slug: str, on: bool) -> dict:
	"""Like or unlike a book (the caller checks it's there). Returns the new state and count."""
	likes = get_like_store()
	if on:
		likes.like(sub, "book", slug)
	else:
		likes.unlike(sub, "book", slug)
	return {"liked": on, "likes": likes.count("book", slug)}


def _recount(sid: str) -> dict:
	likes = get_like_store()
	n, m = likes.count("snippet", sid), likes.count_dislikes("snippet", sid)
	get_snippet_store().set_counts(sid, n, m)
	return {"like_count": n, "dislike_count": m}


def set_reaction(viewer: str, sid: str, value: str | None) -> dict:
	"""Like, dislike, or (None) take back the viewer's reaction to a snippet they can see. Both
	counts are recounted and written whole after each change. Raises SocialNotFound."""
	if value is not None and value not in REACTIONS:
		raise SocialInvalid("Pick like or dislike.")
	_check_feed(viewer)
	_visible_snippet(sid, viewer)
	get_like_store().react(viewer, "snippet", sid, value)
	return {"reaction": value, **_recount(sid)}


def like_snippet(viewer: str, sid: str, on: bool) -> dict:
	"""PUT / DELETE /snippets/{sid}/like, kept for older builds: like, or take back a like (a
	dislike stays)."""
	if on:
		state = set_reaction(viewer, sid, "like")
	else:
		current = get_like_store().reaction(viewer, "snippet", sid)
		state = set_reaction(viewer, sid, None if current == "like" else current)
	return {"liked": state["reaction"] == "like", "likes": state["like_count"]}


def liked_books(sub: str, offset: int, limit: int) -> dict:
	"""The member's liked books, newest like first; books taken out of the catalog are left out."""
	rows = get_like_store().by_sub(sub, "book", offset, limit + 1)
	by_slug = queries._books_by_slug()
	books = [
		{**queries.card(b), "liked_at": r["at"]}
		for r in rows[:limit]
		if (b := by_slug.get(r["target"])) and not b.get("disabled")
	]
	return {"books": books, "next_offset": offset + limit if len(rows) > limit else None}


def liked_snippets(sub: str, offset: int, limit: int) -> dict:
	"""The member's liked snippets, newest like first. Removed or hidden ones, and those by people
	they can't see now, are left out. None while the feed is switched off, and a child has none to
	show: the feed isn't theirs."""
	if not feed_enabled() or is_child(sub):
		return {"snippets": [], "next_offset": None}
	rows = get_like_store().by_sub(sub, "snippet", offset, limit + 1)
	found = get_snippet_store().get_many([r["target"] for r in rows[:limit]])
	docs = [d for r in rows[:limit] if (d := found.get(r["target"])) and not d.get("removed") and not d.get("hidden")]
	sight = _Sight(sub)
	sight.load(d["author"] for d in docs)
	return {
		"snippets": _snippet_docs([d for d in docs if sight.sees(d["author"])], sub),
		"next_offset": offset + limit if len(rows) > limit else None,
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
	"""Oldest first, leaving out comments by people the viewer can't see. Not for children, nor
	while the feed is switched off."""
	_check_feed(viewer)
	sight = _Sight(viewer)
	d = _visible_snippet(sid, viewer, sight)
	rows = get_comment_store().for_snippet(sid, offset, limit + 1, sight.hidden())
	return {
		"comments": [_comment_doc(c, viewer, d["author"]) for c in rows[:limit]],
		"next_offset": offset + limit if len(rows) > limit else None,
		"comments_open": bool(d.get("comments_open", True)) and comments_enabled(),
	}


def add_comment(viewer: str, reader: dict, sid: str, text: str) -> dict:
	"""Needs can_post, comments open on the snippet and everywhere, and the viewer and the
	snippet's author able to see each other. A child comments only on their family's snippets."""
	can_post(viewer, reader)
	if not comments_enabled():
		raise SocialForbidden("comments_paused", "Comments are paused for now.")
	d = _visible_snippet(sid, viewer)
	if not d.get("comments_open", True):
		raise SocialForbidden("comments_closed", "The author turned comments off for this snippet.")
	if not can_see(d["author"], viewer):
		raise SocialForbidden("family_only", "You can comment on snippets from your family.")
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
	if kind == "book" and reason not in BOOK_REPORT_REASONS:
		raise SocialInvalid("Pick what you're reporting and why.")
	target_sub = None
	if kind == "book":
		b = get_catalog_store().book(target)
		if not b or (b.get("disabled") and not queries.keeps(get_reader_store().get_by_sub(viewer), b)):
			raise SocialNotFound("That book isn't here.")
		# Imported here: studio imports this module.
		from application.bookd import studio

		target_sub = studio.owner_of(target)
	elif kind == "snippet":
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
	if r["kind"] == "book":
		b = get_catalog_store().book(r["target"])
		if not b:
			return None
		by = person(r["target_sub"]) if r.get("target_sub") else {"name": b.get("author") or "Unknown", "username": None, "avatar_url": None}
		# One its author took out isn't down for everyone while buyers can still open it.
		return {"text": f"{b['title']} by {b.get('author', '')}".strip(), "by": by, "removed": bool(b.get("disabled")) and not b.get("kept")}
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
	removed = is_suspended(r["target_sub"]) or (not _author_on(reader) and not reader.get("profile_public"))
	return {"text": text, "by": person(r["target_sub"]), "removed": removed}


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
	"""`remove` takes the content down (a snippet or comment; for a profile, turns off author mode,
	makes it private and suspends the member) and closes every open report of it; `dismiss`
	closes this report."""
	store = get_report_store()
	r = store.get(rid)
	if not r:
		raise SocialNotFound("That report isn't here.")
	if action == "dismiss":
		return _admin_report(store.resolve(rid, "dismissed") or r)
	if r["kind"] == "book":
		# Switched off, as from the admin panel's Books: an admin can switch it back on there.
		from application.bookd import admin as book_admin

		book_admin.update_book(r["target"], False, None, None)
	elif r["kind"] == "snippet":
		d = get_snippet_store().get(r["target"])
		if d and not d.get("removed"):
			get_snippet_store().update(r["target"], {"removed": True})
	elif r["kind"] == "comment":
		c = get_comment_store().get(r["target"])
		if c and not c.get("removed"):
			get_comment_store().set_removed(r["target"])
			get_snippet_store().add_comments(c["snippet"], -1)
	elif r.get("target_sub"):
		# With open posting, a private profile alone doesn't stop someone: suspend them too.
		get_suspension_store().suspend(r["target_sub"])
		app.disable_author(r["target_sub"])
		app.set_profile_public(r["target_sub"], False)
	store.resolve_target(r["kind"], r["target"], "removed")
	return _admin_report(store.get(rid) or r)


def suspend(username: str, on: bool) -> dict:
	"""Suspend a member, or lift it. Raises SocialNotFound."""
	sub = sub_for_username(username)
	if not sub:
		raise SocialNotFound("No member goes by that name.")
	store = get_suspension_store()
	if on:
		store.suspend(sub)
	else:
		store.lift(sub)
	d = store.get(sub)
	return {"username": username, "suspended": d is not None, "suspended_at": d["at"] if d else None}


def settings() -> dict:
	return {
		"feed_enabled": feed_enabled(),
		"comments_enabled": comments_enabled(),
		"layout_toggle_enabled": layout_toggle_enabled(),
		"narration_enabled": narration_enabled(),
		"marketplace_enabled": prices.market_enabled(),
		"book_price": prices.book_price(),
		"author_earnings_enabled": prices.earnings_on(),
		"author_share": prices.author_share(),
		"view_rate": prices.view_rate(),
		"payout_min": prices.payout_min(),
	}


def set_settings(
	*, feed_on: bool | None = None, comments_on: bool | None = None, layout_toggle_on: bool | None = None,
	narration_on: bool | None = None, marketplace_on: bool | None = None, book_price: int | None = None,
	earnings_on: bool | None = None, author_share: int | None = None, view_rate: int | None = None,
	payout_min: int | None = None,
) -> dict:
	"""Flip the admins' switches, set what a book costs and what authors get; None leaves one as it is.
	Each takes effect at once. Raises prices.PriceInvalid, before anything changes."""
	amounts = [
		(value, check, save) for value, check, save in (
			(book_price, prices.check, prices.set_book_price),
			(author_share, prices.check_share, prices.set_author_share),
			(view_rate, prices.check_view_rate, prices.set_view_rate),
			(payout_min, prices.check_payout_min, prices.set_payout_min),
		) if value is not None
	]
	for value, check, _ in amounts:
		check(value)
	for value, _, save in amounts:
		save(value)
	flags = get_flag_store()
	if feed_on is not None:
		flags.set("feed_enabled", bool(feed_on))
	if comments_on is not None:
		flags.set("comments_enabled", bool(comments_on))
	if layout_toggle_on is not None:
		flags.set("layout_toggle_enabled", bool(layout_toggle_on))
	if narration_on is not None:
		queries.set_narration(bool(narration_on))
	if marketplace_on is not None:
		prices.set_market(bool(marketplace_on))
	if earnings_on is not None:
		prices.set_earnings(bool(earnings_on))
	return settings()


def features() -> dict:
	"""The switches the app needs for everyone, signed in or not (GET /features)."""
	return {
		"feed_enabled": feed_enabled(),
		"layout_toggle_enabled": layout_toggle_enabled(),
		"narration_enabled": narration_enabled(),
		"marketplace_enabled": prices.market_enabled(),
		"author_earnings_enabled": prices.earnings_on(),
	}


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


# --- erasure ---


def erase_member(sub: str) -> None:
	"""Forget a member's social and family data when they erase their bookd account: their
	snippets with the comments and reactions on them, their own comments, the reactions they gave
	(the counts they touched are recounted), follows and blocks both ways, add requests as child
	or owner, lends, their cart, and their family rows. Reports they sent stay without their name, a
	suspension stays, so coming back doesn't lift it, and so do records of what they paid for."""
	snippets, comments_, likes = get_snippet_store(), get_comment_store(), get_like_store()
	own = snippets.ids_by_author(sub)
	comments_.delete_for_snippets(own)
	likes.delete_targets("snippet", own)
	snippets.delete_all(sub)
	for sid, n in comments_.delete_by(sub).items():
		snippets.add_comments(sid, -n)
	touched = {r["target"] for r in likes.delete_all(sub) if r["kind"] == "snippet"}
	for sid in touched - set(own):
		_recount(sid)
	get_follow_store().delete_all(sub)
	get_block_store().delete_all(sub)
	get_add_request_store().delete_all(sub)
	get_shared_book_store().delete_all(sub)
	get_library_prefs_store().delete(sub)
	get_lend_store().delete_all(sub)
	get_market_store().delete_carts(sub)
	get_report_store().forget_reporter(sub)
	families = get_family_store()
	# An owner's family ends, and each member's child flag and switches reset with it.
	families.delete_family(sub)
	families.delete_member(sub)
