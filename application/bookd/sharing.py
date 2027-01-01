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

With the Marketplace on (prices.market_enabled), everyone in a group has a rank, each with what the one
below it may do and more:
- member: gets books the way the admin chose for all members (MEMBER_BOOKS). By default they ask
  first, so nobody can use up the books everyone shares.
- manager: adds books without asking, answers members' asks, and gets books for members.
- admin, the owner, who pays for the plan: picks the managers, chooses how members get books, gets
  books for anyone, and keeps the invite code, the child accounts and who is in the group.
With it off there are no managers and members add books by themselves.

Lends: nobody can make or claim a new one. Lends already claimed keep their book open until they
expire (lent_to).
"""

import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from application.bookd import plans, prices, queries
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
# An ask for a book lapses after this many days without an answer.
REQUEST_DAYS = 30
# Books a member may ask for in a day.
REQUESTS_PER_DAY = 30

Rank = Literal["admin", "manager", "member"]
# How a group's members get its books: they ask and someone who runs the group says yes, they add them
# by themselves, or neither, and whoever runs the group adds books for them.
MemberBooks = Literal["ask", "add", "off"]
MEMBER_BOOKS: tuple[MemberBooks, ...] = ("ask", "add", "off")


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


# --- ranks ---


def rank_of(m: dict) -> Rank:
	"""The rank of someone in another person's group, from their membership. A child is always a member."""
	manager = m.get("role") == "manager" and controls_of(m) is None and prices.market_enabled()
	return "manager" if manager else "member"


def standing(sub: str, reader: dict | None) -> tuple[str | None, Rank | None]:
	"""(the owner of the group `sub` is in, their rank there), or (None, None) outside one."""
	if _is_payer(reader):
		return sub, "admin"
	m = get_family_store().membership(sub)
	return (m["family"], rank_of(m)) if m and m.get("family") else (None, None)


def _run_by(sub: str, reader: dict) -> str:
	"""The owner of the group `sub` runs, as its admin or a manager."""
	owner, rank = standing(sub, reader)
	if owner is None or rank == "member":
		raise SharingRefused("not_owner", "Only someone who runs the group can do that.")
	return owner


def member_books(owner: str) -> MemberBooks:
	"""How `owner`'s members get books: as the owner chose, "ask" until they choose."""
	how = (get_family_store().family(owner) or {}).get("member_books")
	return how if how in MEMBER_BOOKS else "ask"


def _rule(m: dict | None, reader: dict | None = None, e: plans.Effective | None = None) -> MemberBooks:
	"""How the member with membership `m` gets a book they don't pay for. A child whose owner approves
	their books asks, unless the group's members can't ask at all."""
	if not m or not m.get("family"):
		return "add"
	controls = controls_of(m)
	how: MemberBooks = "add"
	if prices.market_enabled() and rank_of(m) == "member":
		e = e or plans.effective(reader or get_reader_store().get_by_sub(m["sub"]))
		# When the group's plan runs out its members are on plans of their own, with books of their own.
		if e and e.via_family and e.pooled:
			how = member_books(m["family"])
	return "ask" if how == "add" and controls and controls["approve_adds"] else how


def gets_for(sub: str, reader: dict) -> list[dict]:
	"""The memberships of everyone `sub` may get books for, besides themselves, while the group's plan
	runs: an admin for the whole group, a manager for its members."""
	owner, rank = standing(sub, reader)
	if owner is None or rank == "member":
		return []
	if not plans.group_active(reader if owner == sub else get_reader_store().get_by_sub(owner)):
		return []
	return [
		m for m in get_family_store().members(owner)
		if m["sub"] != sub and (rank == "admin" or rank_of(m) == "member")
	]


def _member_doc(m: dict, adults: set[str]) -> dict:
	controls = controls_of(m)
	return {
		"id": member_id(m["sub"]),
		**person(m["sub"]),
		"role": rank_of(m),
		"joined_at": m["joined_at"],
		"child": controls is not None,
		"controls": controls,
		# the owner can mark only members who haven't confirmed 18+ as children
		"adult": m["sub"] in adults,
	}


def family(sub: str, reader: dict) -> dict:
	"""The member's family: as its owner (code, members, seats, waiting requests), as a manager (the
	members under them and waiting requests), as a member, or none."""
	store = get_family_store()
	market = prices.market_enabled()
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
			"requests": len(_asks(sub)),
			"rank": "admin",
			"member_books": member_books(sub) if market else None,
		}
	m = store.membership(sub)
	if m and m.get("family"):
		owner_doc = get_reader_store().get_by_sub(m["family"])
		manager = rank_of(m) == "manager"
		under = [x for x in store.members(m["family"]) if rank_of(x) == "member"] if manager else []
		return {
			"role": "member",
			"kind": _kind(owner_doc),
			"active": plans.group_active(owner_doc),
			"code": None,
			"seats": seats_of(owner_doc),
			"owner": person(m["family"]),
			# Who confirmed they're 18 is the owner's to see.
			"members": [_member_doc(x, set()) for x in under],
			"joined_at": m["joined_at"],
			"requests": len(_asks(m["family"])) if manager else 0,
			"rank": rank_of(m),
			"member_books": member_books(m["family"]) if market else None,
		}
	return {
		"role": "none", "kind": "family", "active": False, "code": None, "seats": FAMILY_SEATS, "owner": None, "members": [],
		"joined_at": None, "requests": 0, "rank": None, "member_books": None,
	}


def member_state(sub: str, e: plans.Effective | None = None) -> dict:
	"""{"role": "owner" | "member" | "none", "rank", "books" (MemberBooks: how they get books they
	don't pay for), "child": bool, "controls": {feed, post, approve_adds} | None} for /me and the
	routes that refuse children. controls only for a child."""
	m = get_family_store().membership(sub)
	controls = controls_of(m)
	reader = get_reader_store().get_by_sub(sub)
	rank: Rank | None = None
	if _is_payer(reader):
		role, rank = "owner", "admin"
	elif m and m.get("family"):
		role, rank = "member", rank_of(m)
	else:
		role = "none"
	return {"role": role, "rank": rank, "books": _rule(m, reader, e), "child": controls is not None, "controls": controls}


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
	get_add_request_store().drop_pending(sub)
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
	role: str | None = None,
) -> dict:
	"""PATCH /me/family/members/{mid}: mark or unmark a child, set whether a child's adds wait for
	approval, and make someone a manager or a member. Children have no feed, so feed and post can't be
	turned on, and can't be managers. Marking someone a child starts approval on, ends all their
	follows and hides what they posted. Only a Family has child accounts."""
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
		store.set_role(sub, None)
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
	if role is not None:
		_check_market()
		if role == "manager" and controls is not None:
			raise SharingRefused("child", "A child account can't be a manager.", 409)
		store.set_role(sub, "manager" if role == "manager" else None)
		if role == "manager":
			# They add books by themselves from now on.
			requests.drop_pending(sub)
	store.set_child(sub, controls is not None, controls)
	return family(owner, reader)


def _check_market() -> None:
	if not prices.market_enabled():
		raise SharingRefused("market_off", "The Marketplace is closed for now.", 409)


def set_member_books(owner: str, reader: dict, how: MemberBooks) -> dict:
	"""PATCH /me/family: how the group's members get books, for its admin to choose. Asks that nobody
	has to answer anymore go."""
	if not _is_payer(reader):
		raise SharingRefused("not_owner", "Only the family's owner can do that.")
	_check_market()
	_ensure_code(owner)
	store = get_family_store()
	store.set_member_books(owner, how)
	for m in store.members(owner):
		if _rule(m) != "ask":
			get_add_request_store().drop_pending(m["sub"])
	return family(owner, reader)


# --- add requests ---


def _request_id(child: str, book: str) -> str:
	"""The id the API shows: the child's member id and the slug, never the stored id (it holds a sub)."""
	return f"{member_id(child)}:{book}"


def _waiting(r: dict | None) -> bool:
	return bool(r) and r["status"] == "pending" and r["created_at"] >= _ago(REQUEST_DAYS)  # type: ignore[index]


def add_rule(sub: str) -> MemberBooks:
	"""How `sub` gets a book they don't pay for."""
	return _rule(get_family_store().membership(sub))


def approval_for(
	sub: str, slug: str, reader: dict | None = None, e: plans.Effective | None = None
) -> Literal["needed", "pending", "off"] | None:
	"""What stops the member adding `slug` by themselves: they have to ask ("needed", or "pending" while
	their ask waits), or they can't even ask ("off"). None: nothing does. A book bought for them is
	theirs, and so, but for a child, is one they added earlier this month: it costs the group nothing."""
	m = get_family_store().membership(sub)
	rule = _rule(m, reader, e)
	if rule == "add":
		return None
	reader = reader or get_reader_store().get_by_sub(sub) or {}
	if slug in queries.bought(reader) or (controls_of(m) is None and slug in queries.adds_this_month(reader)):
		return None
	if rule == "off":
		return "off"
	return "pending" if _waiting(get_add_request_store().get(sub, slug)) else "needed"


def request_add(sub: str, slug: str) -> dict:
	"""Ask whoever runs the member's group to add `slug` to their Library. Asking again while it waits
	changes nothing. Raises SharingRefused: not_child (they add books by themselves), ask_off (the
	group's members can't ask), rate_limited (REQUESTS_PER_DAY books asked in a day, 429)."""
	m = get_family_store().membership(sub)
	rule = _rule(m)
	if rule == "add":
		raise SharingRefused("not_child", "You can add books yourself.", 409)
	if rule == "off":
		owner = m["family"]  # type: ignore[index]
		raise SharingRefused("ask_off", f"{person(owner)['name']} picks the books for this {_group_name(owner)}.")
	store = get_add_request_store()
	r = store.get(sub, slug)
	if not _waiting(r):
		if store.count_asked(sub, _ago(1)) >= REQUESTS_PER_DAY:
			raise SharingRefused("rate_limited", "You've asked for a lot of books today. Try again tomorrow.", 429)
		r = store.ask(sub, m["family"], slug, _now().isoformat())  # type: ignore[index]
	return {"id": _request_id(sub, slug), "book": slug, "status": "pending", "created_at": r["created_at"]}  # type: ignore[index]


def _asks(owner: str) -> list[dict]:
	"""The group's waiting asks, newest first: from people still in it who still have to ask, for
	books still in the catalog."""
	rows = get_add_request_store().pending(owner, _ago(REQUEST_DAYS))
	if not rows:
		return []
	who = {r["child"] for r in rows}
	asking = {m["sub"] for m in get_family_store().members(owner) if m["sub"] in who and _rule(m) == "ask"}
	by_slug = queries._books_by_slug()
	return [
		r for r in rows
		if r["child"] in asking and r["book"] in by_slug and not by_slug[r["book"]].get("disabled")
	]


def add_requests(sub: str, reader: dict) -> dict:
	"""The asks waiting on `sub`, newest first, as the admin or a manager of their group. Empty for
	anyone else."""
	owner, rank = standing(sub, reader)
	if owner is None or rank == "member":
		return {"requests": []}
	by_slug = queries._books_by_slug()
	usual = prices.book_price() if prices.market_enabled() else None
	return {"requests": [
		{
			"id": _request_id(r["child"], r["book"]),
			"child": {"id": member_id(r["child"]), **person(r["child"])},
			"book": queries.card(by_slug[r["book"]]),
			"price": None if usual is None else prices.price_of(by_slug[r["book"]], usual),
			"created_at": r["created_at"],
		}
		for r in _asks(owner)
	]}


def asked(sub: str, slugs: list[str]) -> set[str]:
	"""Which of these books the member asked for and still waits on."""
	return get_add_request_store().asked_by(sub, slugs, _ago(REQUEST_DAYS))


def settle_request(sub: str, slug: str) -> None:
	"""`sub` got `slug` some other way than their ask being approved, so nobody has to answer it."""
	store = get_add_request_store()
	if _waiting(store.get(sub, slug)):
		store.decide(sub, slug, "approved")


def _find_request(owner: str, rid: str) -> dict:
	hit = next(
		(r for r in get_add_request_store().pending(owner, _ago(REQUEST_DAYS)) if _request_id(r["child"], r["book"]) == rid),
		None,
	)
	if not hit:
		raise SharingRefused("not_found", "That request isn't waiting anymore.", 404)
	return hit


def approve_request(sub: str, reader: dict, rid: str) -> dict:
	"""Add the book to the Library of whoever asked, using one of the month's books. Returns what's
	left to answer. For the admin and managers."""
	from application.bookd.service import get_bookd_app
	from domain.bookd.aggregate import QuotaReached

	owner = _run_by(sub, reader)
	r = _find_request(owner, rid)
	store = get_add_request_store()
	m = get_family_store().membership(r["child"])
	if not m or m.get("family") != owner or _rule(m) == "add":
		store.drop_pending(r["child"])
		raise SharingRefused("not_child", "They don't need to ask you anymore.", 409)
	b = get_catalog_store().book(r["book"])
	if not b or b.get("disabled"):
		store.decide(r["child"], r["book"], "denied")
		raise SharingRefused("not_found", "That book isn't in the catalog anymore.", 404)
	try:
		get_bookd_app().add_to_list(r["child"], r["book"])
	except QuotaReached:
		raise SharingRefused("limit_reached", "There are no books left this month.", 409)
	store.decide(r["child"], r["book"], "approved")
	return add_requests(sub, reader)


def deny_request(sub: str, reader: dict, rid: str) -> dict:
	r = _find_request(_run_by(sub, reader), rid)
	get_add_request_store().decide(r["child"], r["book"], "denied")
	return add_requests(sub, reader)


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

