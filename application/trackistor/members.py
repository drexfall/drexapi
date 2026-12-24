"""Who uses Trackistor. There are two roles: an admin's token grants admin:trackistor, everyone else
who signs in is a user."""

from datetime import datetime, timezone
from typing import Literal

from application.accounts import get_accounts_app
from infrastructure.persistence.trackistor import get_bom_store, get_member_store

Role = Literal["admin", "user"]
PAGE_SIZE = 50


def visit(sub: str, role: Role) -> dict:
	"""The member's own account, noted as seen now: the admin panel's Members page reads those notes,
	because roles live in Auth0 and only a token says who holds one."""
	profile = get_accounts_app().get_by_sub(sub) or {}
	fields = {
		"username": profile.get("username") or "", "name": profile.get("display_name") or "",
		"email": profile.get("email") or "", "role": role,
	}
	get_member_store().seen(sub, fields, datetime.now(timezone.utc))
	return {**fields, "avatarUrl": profile.get("avatar_url") or ""}


def _out(doc: dict, usage: dict) -> dict:
	return {
		**{k: doc.get(k) for k in ("username", "name", "email", "role", "firstSeenAt", "lastSeenAt")},
		"lists": usage.get("lists", 0), "parts": usage.get("parts", 0), "changedAt": usage.get("changedAt"),
	}


def page(q: str, role: Role | None, page: int) -> dict:
	docs, total = get_member_store().page(q, role, (page - 1) * PAGE_SIZE, PAGE_SIZE)
	usage = get_bom_store().usage_by_owner([d["sub"] for d in docs])
	return {
		"items": [_out(d, usage.get(d["sub"], {})) for d in docs],
		"total": total, "page": page, "pageSize": PAGE_SIZE,
	}


def one(username: str) -> dict | None:
	"""How much they keep, never what: lists are private."""
	doc = get_member_store().get_by_username(username)
	return _out(doc, get_bom_store().usage_by_owner([doc["sub"]]).get(doc["sub"], {})) if doc else None
