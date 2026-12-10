"""Lending books and Family Gold.

Lends: a member whose plan lends books (Navy 1 a month, Gold and Family Gold 3) makes a link for
one book. The first other signed-in member to open it before LEND_CLAIM_DAYS gets that book in
full (text, not narration) for LEND_DAYS. A lend counts against the month it was made in, claimed
or not. Members who can already read every chapter can't claim one, so the link stays for someone
who can't.

Families: the payer of Family Gold shares an invite code. Up to `seats` people (the payer
included) get Gold while the payer's plan lasts. Each keeps their own account, library, progress
and lends. A member joins a family at most once in FAMILY_REJOIN_DAYS, except to rejoin the same
family, so a plan can't become a rotating group buy.
"""

import secrets
from datetime import datetime, timedelta, timezone

from application.bookd import plans, queries
from application.bookd.social import member_id, person
from domain.bookd.tiers import FAMILY_REJOIN_DAYS, LEND_CLAIM_DAYS, LEND_DAYS, TIERS, tier_id, unlock_period
from infrastructure.persistence.bookd import get_reader_store
from infrastructure.persistence.bookd_social import get_family_store, get_lend_store

# Invite codes: no 0/O or 1/I/L, so they read aloud and type cleanly.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8


class SharingRefused(Exception):
	def __init__(self, reason: str, message: str, status: int = 403):
		super().__init__(message)
		self.reason = reason
		self.status = status


def _now() -> datetime:
	return datetime.now(timezone.utc)


# --- lends ---


def lends_allowed(reader: dict) -> int:
	e = plans.effective(reader)
	return TIERS[e.tier].lends if e else 0


def lends_used(sub: str) -> int:
	return get_lend_store().count_period(sub, unlock_period())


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


def create_lend(sub: str, reader: dict, book: str) -> dict:
	allowed = lends_allowed(reader)
	if allowed == 0:
		raise SharingRefused("upgrade", "Lending books comes with Navy and Gold.")
	used = lends_used(sub)
	if used >= allowed:
		books = "book" if allowed == 1 else "books"
		raise SharingRefused("limit_reached", f"You've lent your {allowed} {books} this month.")
	claim_by = (_now() + timedelta(days=LEND_CLAIM_DAYS)).isoformat()
	return lend_doc(get_lend_store().add(sub, book, unlock_period(), claim_by), sub)


def my_lends(sub: str, reader: dict, offset: int, limit: int) -> dict:
	rows = get_lend_store().by_lender(sub, offset, limit + 1)
	now = _now().isoformat()
	return {
		"lends": [lend_doc(d, sub) for d in rows[:limit]],
		"received": [lend_doc(d, sub) for d in get_lend_store().received(sub, now)] if offset == 0 else [],
		"used": lends_used(sub),
		"allowed": lends_allowed(reader),
		"next_offset": offset + limit if len(rows) > limit else None,
	}


def get_lend(lid: str, viewer: str | None) -> dict:
	d = get_lend_store().get(lid)
	if not d:
		raise SharingRefused("not_found", "That lend link isn't valid.", 404)
	return lend_doc(d, viewer)


def claim_lend(sub: str, reader: dict, lid: str) -> dict:
	store = get_lend_store()
	d = store.get(lid)
	if not d:
		raise SharingRefused("not_found", "That lend link isn't valid.", 404)
	now = _now()
	if d.get("recipient") == sub:
		return lend_doc(d, sub)
	if d["lender"] == sub:
		raise SharingRefused("own_lend", "Send this link to a friend: it's for them.", 400)
	if d.get("recipient"):
		raise SharingRefused("taken", "Someone already opened this lend.", 409)
	if d["claim_by"] <= now.isoformat():
		raise SharingRefused("lapsed", "This lend link has lapsed.", 410)
	e = plans.effective(reader)
	if e and TIERS[e.tier].chapters is None:
		raise SharingRefused("already_open", "Your plan already opens every chapter of this book.", 409)
	expires = (now + timedelta(days=LEND_DAYS)).isoformat()
	if not store.claim(lid, sub, now.isoformat(), expires):
		raise SharingRefused("taken", "Someone already opened this lend.", 409)
	return lend_doc(store.get(lid) or d, sub)


def lent_to(sub: str, book: str) -> bool:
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


def _is_payer(reader: dict) -> bool:
	return tier_id(reader.get("tier")) == "family"


def family(sub: str, reader: dict) -> dict:
	"""The member's family: as its payer (code, members, seats), as a member, or none."""
	store = get_family_store()
	if _is_payer(reader):
		fam = _ensure_code(sub)
		members = store.members(sub)
		return {
			"role": "owner",
			"active": plans.own_active(reader),
			"code": fam["code"],
			"seats": TIERS["family"].seats,
			"owner": person(sub),
			"members": [{"id": member_id(m["sub"]), **person(m["sub"]), "joined_at": m["joined_at"]} for m in members],
			"joined_at": None,
		}
	m = store.membership(sub)
	if m and m.get("family"):
		payer = get_reader_store().get_by_sub(m["family"])
		return {
			"role": "member",
			"active": bool(payer and _is_payer(payer) and plans.own_active(payer)),
			"code": None,
			"seats": TIERS["family"].seats,
			"owner": person(m["family"]),
			"members": [],
			"joined_at": m["joined_at"],
		}
	return {"role": "none", "active": False, "code": None, "seats": TIERS["family"].seats, "owner": None, "members": [], "joined_at": None}


def rotate_code(sub: str, reader: dict) -> dict:
	"""A new invite code; the old one stops working. Members already in stay."""
	if not _is_payer(reader):
		raise SharingRefused("not_owner", "Only the person who pays for Family Gold has an invite code.")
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
	payer = get_reader_store().get_by_sub(owner)
	if not payer or not _is_payer(payer) or not plans.own_active(payer):
		raise SharingRefused("family_inactive", "That family's plan isn't active right now.", 409)
	if _is_payer(reader) and store.count_members(sub) > 0:
		raise SharingRefused("owner_elsewhere", "You pay for a family yourself: remove its members first.", 409)
	m = store.membership(sub)
	if m and m.get("family") == owner:
		return family(sub, reader)
	if m and m.get("family"):
		raise SharingRefused("in_family", "Leave your current family first.", 409)
	if m and m.get("last_joined_at") and m.get("last_family") != owner:
		next_join = datetime.fromisoformat(m["last_joined_at"]) + timedelta(days=FAMILY_REJOIN_DAYS)
		if next_join > _now():
			raise SharingRefused(
				"rejoin_limit",
				f"You can join a different family from {next_join.date().isoformat()}: one a year.",
				409,
			)
	if store.count_members(owner) + 1 >= TIERS["family"].seats:
		raise SharingRefused("family_full", "That family is full.", 409)
	store.join(sub, owner, _now().isoformat())
	return family(sub, reader)


def leave(sub: str, reader: dict) -> dict:
	get_family_store().leave(sub)
	return family(sub, reader)


def remove_member(owner: str, reader: dict, mid: str) -> dict:
	if not _is_payer(reader):
		raise SharingRefused("not_owner", "Only the person who pays for Family Gold can remove members.")
	store = get_family_store()
	hit = next((m for m in store.members(owner) if member_id(m["sub"]) == mid), None)
	if not hit:
		raise SharingRefused("not_found", "That person isn't in your family.", 404)
	store.leave(hit["sub"])
	return family(owner, reader)
