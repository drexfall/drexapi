"""Families, and what's left of lending.

Families: a member whose plan is a Duo (DUO_SEATS people) or a Family (FAMILY_SEATS people) owns a
group and shares an invite code. A person is in one Duo or Family at a time, their own or someone
else's: to join another they leave the one they're in, and an owner first moves to a plan for one
person. The group stands while the owner's stored plan is a Duo or Family,
lapsed or not, and gives its members the plan only while that plan runs (plans.group_active). Each
member keeps their own account, Library and progress; the plan's books a month are for everyone in
it together (plans.effective). A member joins a group at most once in FAMILY_REJOIN_DAYS, except to
rejoin the same one, so a plan can't become a rotating group buy.

In a Family, the owner can mark a member who hasn't confirmed they're 18 or over as a child, and
switch per child whether the books they add wait for the owner's approval. Children have no feed. A
child can't leave a family; the owner removes them.

Lends: nobody can make or claim a new one. Lends already claimed keep their book open until they
expire (lent_to).
"""

import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from application.bookd import plans, queries
from application.bookd.social import CHILD_DEFAULTS, controls_of, member_id, person
from domain.bookd.tiers import FAMILY_REJOIN_DAYS, FAMILY_SEATS, TIERS, duo_of, plan_of, seats_of
from infrastructure.persistence.bookd import get_catalog_store, get_reader_store
from infrastructure.persistence.bookd_social import (
	get_add_request_store,
	get_family_store,
	get_follow_store,
	get_lend_store,
	get_shared_book_store,
)

# Invite codes: no 0/O or 1/I/L, so they read aloud and type cleanly.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8
# A child's ask for a book lapses after this many days without an answer.
REQUEST_DAYS = 30
# Books a child may ask for in a day.
REQUESTS_PER_DAY = 30


class SharingRefused(Exception):
	def __init__(self, reason: str, message: str, status: int = 403):
		super().__init__(message)
		self.reason = reason
		self.status = status


def _now() -> datetime:
	return datetime.now(timezone.utc)


def _ago(days: int) -> str:
	return (_now() - timedelta(days=days)).isoformat()


# --- lends ---


def _status(d: dict, now: str) -> str:
	if d.get("recipient"):
		return "active" if (d.get("expires_at") or "") > now else "ended"
	return "open" if d["claim_by"] > now else "lapsed"


def lend_doc(d: dict, viewer: str | None) -> dict:
	now = _now().isoformat()
	mine = viewer == d["lender"]
	return {
		"id": d["id"],
		"book": queries.card_of(d["book"]),
		"lender": person(d["lender"]),
		"status": _status(d, now),
		"created_at": d["created_at"],
		"claim_by": d["claim_by"],
		"claimed_at": d.get("claimed_at"),
		"expires_at": d.get("expires_at"),
		"mine": mine,
		"yours": viewer is not None and viewer == d.get("recipient"),
		# the lender sees who has it; nobody else does
		"recipient": person(d["recipient"]) if mine and d.get("recipient") else None,
	}


def get_lend(lid: str, viewer: str | None) -> dict:
	"""What a lend link holds, for links already sent."""
	d = get_lend_store().get(lid)
	if not d:
		raise SharingRefused("not_found", "That lend link isn't valid.", 404)
	return lend_doc(d, viewer)


def lent_to(sub: str, book: str) -> bool:
	"""A claimed lend still opens this book for them."""
	return get_lend_store().active_for(sub, book, _now().isoformat())


# --- families ---


def _new_code() -> str:
	return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(CODE_LENGTH))


def _ensure_code(owner: str, rotate: bool = False) -> dict:
	store = get_family_store()
	fam = store.family(owner)
	if fam and fam.get("code") and not rotate:
		return fam
	for _ in range(5):
		code = _new_code()
		if store.by_code(code) is None:
			return store.set_code(owner, code)
	raise RuntimeError("couldn't make a unique family code")


def _is_payer(reader: dict | None) -> bool:
	"""A group exists while its owner's stored plan is a Duo or Family. A lapsed one stays, with its
	members and children, and gives them nothing until it's bought again (plans.group_active)."""
	return bool(reader) and plan_of(reader)[1]  # type: ignore[arg-type]


def _kind(owner_doc: dict | None) -> str:
	return "duo" if duo_of(owner_doc) else "family"


def _group_name(owner: str) -> str:
	"""Duo or Family, for the group `owner` holds."""
	return "Duo" if duo_of(get_reader_store().get_by_sub(owner)) else "Family"


def other_group(sub: str) -> str | None:
	"""Duo or Family when `sub` is a member of someone else's group, else None. A person is in one
	at a time, so they leave it before they buy their own."""
	m = get_family_store().membership(sub)
	if m and m.get("family") and m["family"] != sub:
		return _group_name(m["family"])
	return None


def why_not_group(owner: str, seats: int, adults_only: bool, child_controls: bool = True) -> tuple[str, str] | None:
	"""(reason, message) when the owner's current members don't fit a family-type plan with
	`seats` places, adults only when the plan says so and no child accounts without child controls
	(a Duo), else None. Checked before an owner switches plans."""
	members = get_family_store().members(owner)
	if len(members) + 1 > seats:
		return (
			"too_many_members",
			f"{len(members) + 1} people share your plan now, and this one holds {seats}. Remove members first.",
		)
	if not child_controls and any(controls_of(m) is not None for m in members):
		return ("duo_child", "Only a Family has child accounts. Turn off Child account for your members first.")
	if adults_only:
		readers = get_reader_store().get_many_by_sub([m["sub"] for m in members])
		if any(controls_of(m) is not None or not (readers.get(m["sub"]) or {}).get("adult_confirmed_at") for m in members):
			return ("duo_adults", "This plan is for adults: everyone in it must have confirmed they're 18 or over.")
	return None


def _member_doc(m: dict, adults: set[str]) -> dict:
	controls = controls_of(m)
	return {
		"id": member_id(m["sub"]),
		**person(m["sub"]),
		"joined_at": m["joined_at"],
		"child": controls is not None,
		"controls": controls,
		# the owner can mark only members who haven't confirmed 18+ as children
		"adult": m["sub"] in adults,
	}


def family(sub: str, reader: dict) -> dict:
	"""The member's family: as its owner (code, members, seats, waiting requests), as a member,
	or none."""
	store = get_family_store()
	if _is_payer(reader):
		fam = _ensure_code(sub)
		members = store.members(sub)
		readers = get_reader_store().get_many_by_sub([m["sub"] for m in members])
		adults = {s for s, r in readers.items() if (r or {}).get("adult_confirmed_at")}
		return {
			"role": "owner",
			"kind": _kind(reader),
			"active": plans.group_active(reader),
			"code": fam["code"],
			"seats": seats_of(reader),
			"owner": person(sub),
			"members": [_member_doc(m, adults) for m in members],
			"joined_at": None,
			"requests": get_add_request_store().count_pending(sub, _ago(REQUEST_DAYS)),
		}
	m = store.membership(sub)
	if m and m.get("family"):
		owner_doc = get_reader_store().get_by_sub(m["family"])
		return {
			"role": "member",
			"kind": _kind(owner_doc),
			"active": plans.group_active(owner_doc),
			"code": None,
			"seats": seats_of(owner_doc),
			"owner": person(m["family"]),
			"members": [],
			"joined_at": m["joined_at"],
			"requests": 0,
		}
	return {
		"role": "none", "kind": "family", "active": False, "code": None, "seats": FAMILY_SEATS, "owner": None, "members": [],
		"joined_at": None, "requests": 0,
	}


def member_state(sub: str) -> dict:
	"""{"role": "owner" | "member" | "none", "child": bool, "controls": {feed, post,
	approve_adds} | None} for /me and the routes that refuse children. controls only for a child."""
	m = get_family_store().membership(sub)
	controls = controls_of(m)
	if _is_payer(get_reader_store().get_by_sub(sub)):
		role = "owner"
	elif m and m.get("family"):
		role = "member"
	else:
		role = "none"
	return {"role": role, "child": controls is not None, "controls": controls}


def can_drop_family(owner_sub: str) -> bool:
	"""An owner can turn their family off only once nobody else is in it."""
	return get_family_store().count_members(owner_sub) == 0


def rotate_code(sub: str, reader: dict) -> dict:
	"""A new invite code; the old one stops working. Members already in stay."""
	if not _is_payer(reader):
		raise SharingRefused("not_owner", "Only the family's owner has an invite code.")
	_ensure_code(sub, rotate=True)
	return family(sub, reader)


def join(sub: str, reader: dict, code: str) -> dict:
	store = get_family_store()
	fam = store.by_code(code.strip().upper())
	if not fam:
		raise SharingRefused("not_found", "That family code isn't valid.", 404)
	owner = fam["owner"]
	if owner == sub:
		raise SharingRefused("own_family", "That's your own family's code.", 400)
	owner_doc = get_reader_store().get_by_sub(owner)
	if not plans.group_active(owner_doc):
		raise SharingRefused("family_inactive", "That family isn't open right now.", 409)
	duo = duo_of(owner_doc)
	t = TIERS[plan_of(owner_doc)[0]]
	if t.adults_only and not reader.get("adult_confirmed_at"):
		raise SharingRefused("adult_only", f"A {t.name} is for adults. Confirm you're 18 or over first.", 409)
	if _is_payer(reader):
		# One Duo or Family at a time, and an owner is in their own, lapsed or not, members or none.
		mine = TIERS[plan_of(reader)[0]].name
		first = "remove its members and move" if store.count_members(sub) > 0 else "move"
		raise SharingRefused(
			"owner_elsewhere", f"You're in your own {mine}. To join another, {first} to a plan for one person first.", 409
		)
	m = store.membership(sub)
	if m and m.get("family") == owner:
		return family(sub, reader)
	if m and m.get("family"):
		raise SharingRefused("in_family", f"You're already in a {_group_name(m['family'])}. Leave it before you join another.", 409)
	if m and m.get("last_joined_at") and m.get("last_family") != owner:
		next_join = datetime.fromisoformat(m["last_joined_at"]) + timedelta(days=FAMILY_REJOIN_DAYS)
		if next_join > _now():
			raise SharingRefused(
				"rejoin_limit",
				f"You can join a different family from {next_join.date().isoformat()}: one a year.",
				409,
			)
	if store.count_members(owner) + 1 >= seats_of(owner_doc):
		raise SharingRefused("family_full", "That Duo is full." if duo else "That family is full.", 409)
	store.join(sub, owner, _now().isoformat())
	return family(sub, reader)


def leave(sub: str, reader: dict) -> dict:
	"""Leave the family you're in. A child can't: the owner removes them."""
	if controls_of(get_family_store().membership(sub)) is not None:
		raise SharingRefused("child", "Ask the family's owner to remove you.")
	get_family_store().leave(sub)
	return family(sub, reader)


def _find_member(owner: str, reader: dict, mid: str) -> dict:
	if not _is_payer(reader):
		raise SharingRefused("not_owner", "Only the family's owner can do that.")
	hit = next((m for m in get_family_store().members(owner) if member_id(m["sub"]) == mid), None)
	if not hit:
		raise SharingRefused("not_found", "That person isn't in your family.", 404)
	return hit


def remove_member(owner: str, reader: dict, mid: str) -> dict:
	hit = _find_member(owner, reader, mid)
	get_family_store().leave(hit["sub"])
	get_add_request_store().drop_pending(hit["sub"])
	return family(owner, reader)


def update_member(
	owner: str,
	reader: dict,
	mid: str,
	child: bool | None = None,
	feed: bool | None = None,
	post: bool | None = None,
	approve_adds: bool | None = None,
) -> dict:
	"""PATCH /me/family/members/{mid}: mark or unmark a child, and set whether a child's adds wait
	for approval. Children have no feed, so feed and post can't be turned on. Marking someone a child
	starts approval on, ends all their follows and hides what they posted. Only a Family has child
	accounts."""
	if mid == member_id(owner):
		raise SharingRefused("own_row", "You can't change these for yourself.", 400)
	hit = _find_member(owner, reader, mid)
	sub = hit["sub"]
	store, requests = get_family_store(), get_add_request_store()
	controls = controls_of(hit)
	if feed or post:
		raise SharingRefused("child_no_feed", "Child accounts don't get the feed.", 409)
	if child is True and controls is None:
		if not TIERS[plan_of(reader)[0]].child_controls:
			raise SharingRefused("duo", "Only a Family has child accounts.", 409)
		if (get_reader_store().get_by_sub(sub) or {}).get("adult_confirmed_at"):
			raise SharingRefused(
				"adult", "Only someone who hasn't confirmed they're 18 or over can be a child account.", 409
			)
		controls = dict(CHILD_DEFAULTS)
		# No feed for children: every follow either way ends.
		get_follow_store().end_outside(sub, [])
	elif child is False and controls is not None:
		controls = None
		requests.drop_pending(sub)
	switches = {"approve_adds": approve_adds} if approve_adds is not None else {}
	if switches:
		if controls is None:
			raise SharingRefused("not_child", "Those switches are for child accounts.", 409)
		controls.update(switches)
		if switches.get("approve_adds") is False:
			requests.drop_pending(sub)
	store.set_child(sub, controls is not None, controls)
	return family(owner, reader)


# --- add requests ---


def _request_id(child: str, book: str) -> str:
	"""The id the API shows: the child's member id and the slug, never the stored id (it holds a sub)."""
	return f"{member_id(child)}:{book}"


def _waiting(r: dict | None) -> bool:
	return bool(r) and r["status"] == "pending" and r["created_at"] >= _ago(REQUEST_DAYS)  # type: ignore[index]


def add_needs_approval(sub: str) -> bool:
	"""A child whose books wait for the owner's approval."""
	controls = controls_of(get_family_store().membership(sub))
	return bool(controls and controls["approve_adds"])


def approval_for(sub: str, slug: str) -> Literal["needed", "pending"] | None:
	"""For a child whose adds need approval: "pending" while an ask for this book waits, else
	"needed". None for everyone else."""
	if not add_needs_approval(sub):
		return None
	return "pending" if _waiting(get_add_request_store().get(sub, slug)) else "needed"


def request_add(sub: str, slug: str) -> dict:
	"""Ask the family's owner to add `slug` to a child's Library. Asking again while it waits
	changes nothing. Raises SharingRefused: not_child (their adds don't need approval),
	rate_limited (REQUESTS_PER_DAY books asked in a day, 429)."""
	m = get_family_store().membership(sub)
	controls = controls_of(m)
	if not controls or not controls["approve_adds"]:
		raise SharingRefused("not_child", "You can add books yourself.", 409)
	store = get_add_request_store()
	r = store.get(sub, slug)
	if not _waiting(r):
		if store.count_asked(sub, _ago(1)) >= REQUESTS_PER_DAY:
			raise SharingRefused("rate_limited", "You've asked for a lot of books today. Try again tomorrow.", 429)
		r = store.ask(sub, m["family"], slug, _now().isoformat())  # type: ignore[index]
	return {"id": _request_id(sub, slug), "book": slug, "status": "pending", "created_at": r["created_at"]}  # type: ignore[index]


def add_requests(owner: str, reader: dict) -> dict:
	"""The owner's waiting asks, newest first: from members who are still children, for books still
	in the catalog. Empty for anyone who doesn't own a family."""
	if not _is_payer(reader):
		return {"requests": []}
	members = {m["sub"]: m for m in get_family_store().members(owner)}
	by_slug = queries._books_by_slug()
	out = []
	for r in get_add_request_store().pending(owner, _ago(REQUEST_DAYS)):
		b = by_slug.get(r["book"])
		if controls_of(members.get(r["child"])) is None or not b or b.get("disabled"):
			continue
		out.append({
			"id": _request_id(r["child"], r["book"]),
			"child": {"id": member_id(r["child"]), **person(r["child"])},
			"book": queries.card(b),
			"created_at": r["created_at"],
		})
	return {"requests": out}


def _find_request(owner: str, reader: dict, rid: str) -> dict:
	if not _is_payer(reader):
		raise SharingRefused("not_owner", "Only the family's owner can do that.")
	hit = next(
		(r for r in get_add_request_store().pending(owner, _ago(REQUEST_DAYS)) if _request_id(r["child"], r["book"]) == rid),
		None,
	)
	if not hit:
		raise SharingRefused("not_found", "That request isn't waiting anymore.", 404)
	return hit


def approve_request(owner: str, reader: dict, rid: str) -> dict:
	"""Add the book to the child's Library, spending one of the child's books this month. Returns
	what's left to answer."""
	from application.bookd.service import get_bookd_app
	from domain.bookd.aggregate import QuotaReached

	r = _find_request(owner, reader, rid)
	store = get_add_request_store()
	m = get_family_store().membership(r["child"])
	if not m or m.get("family") != owner or controls_of(m) is None:
		store.drop_pending(r["child"])
		raise SharingRefused("not_child", "They aren't a child in your family anymore.", 409)
	b = get_catalog_store().book(r["book"])
	if not b or b.get("disabled"):
		store.decide(r["child"], r["book"], "denied")
		raise SharingRefused("not_found", "That book isn't in the catalog anymore.", 404)
	try:
		get_bookd_app().add_to_list(r["child"], r["book"])
	except QuotaReached:
		name = person(r["child"])["name"]
		raise SharingRefused("limit_reached", f"{name} has no books left this month.", 409)
	store.decide(r["child"], r["book"], "approved")
	return add_requests(owner, reader)


def deny_request(owner: str, reader: dict, rid: str) -> dict:
	r = _find_request(owner, reader, rid)
	get_add_request_store().decide(r["child"], r["book"], "denied")
	return add_requests(owner, reader)


# --- shared books (Duo and Family) ---


def group_of(sub: str) -> list[str]:
	"""Everyone in the member's Duo or Family, them included, owner first, while its plan runs and
	shares books; [] otherwise. Shares made while it lapsed come back when it's bought again."""
	store = get_family_store()
	reader = get_reader_store().get_by_sub(sub)
	if _is_payer(reader):
		owner, owner_doc = sub, reader
	else:
		m = store.membership(sub)
		owner = (m or {}).get("family")
		owner_doc = get_reader_store().get_by_sub(owner) if owner else None
	if not owner or not plans.group_active(owner_doc) or not TIERS[plan_of(owner_doc)[0]].sharing:
		return []
	return [owner, *(m["sub"] for m in store.members(owner))]


def _holds(reader: dict | None, book: str) -> bool:
	return bool(reader) and any(i["book"] == book for i in reader.get("my_list", []))


def shared_by(sub: str, book: str) -> str | None:
	"""Who in the member's group shares `book` with them, if anyone: a share counts while the book
	is in the sharer's Library."""
	others = [s for s in group_of(sub) if s != sub]
	sharers = get_shared_book_store().sharers(book, others)
	if not sharers:
		return None
	readers = get_reader_store().get_many_by_sub(sharers)
	return next((s for s in sharers if _holds(readers.get(s), book)), None)


def share_state(sub: str, reader: dict | None, book: str) -> dict:
	"""For the book page: whether the member can share `book` (in a group, book in their Library),
	whether they do, and who shares it with them."""
	group = group_of(sub) if reader else []
	mine = _holds(reader, book)
	by = shared_by(sub, book) if group and not mine else None
	return {
		"shareable": bool(group) and len(group) > 1 and mine,
		"shared_by_me": bool(group) and mine and get_shared_book_store().is_shared(sub, book),
		"shared_by": person(by) if by else None,
	}


def share_book(sub: str, reader: dict, book: str, on: bool) -> dict:
	"""Share `book` with your Duo or Family, or stop. Raises SharingRefused: no_group (not in a Duo
	or Family), not_in_library (only books in your Library can be shared)."""
	store = get_shared_book_store()
	if not on:
		store.unshare(sub, book)
		return share_state(sub, reader, book)
	if not group_of(sub):
		raise SharingRefused("no_group", "Sharing books comes with Duo and Family plans.", 403)
	if not _holds(reader, book):
		raise SharingRefused("not_in_library", "Add the book to your library first, then share it.", 409)
	store.share(sub, book)
	return share_state(sub, reader, book)


def shelf(sub: str, reader: dict) -> dict:
	"""The shared shelf: books you share with your group, and books others in it share with you."""
	group = group_of(sub)
	if not group:
		return {"mine": [], "shared": []}
	readers = get_reader_store().get_many_by_sub(group)
	mine, shared, seen = [], [], set()
	for d in get_shared_book_store().by_subs(group):
		if not _holds(readers.get(d["sub"]), d["book"]):
			continue
		b = queries._books_by_slug().get(d["book"])
		if not b or b.get("disabled"):
			continue
		card = queries.card(b)
		if d["sub"] == sub:
			mine.append(card)
		elif d["book"] not in seen and not _holds(reader, d["book"]):
			seen.add(d["book"])
			shared.append({"book": card, "shared_by": person(d["sub"])})
	return {"mine": mine, "shared": shared}

