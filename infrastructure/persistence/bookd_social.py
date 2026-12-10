"""bookd's social and sharing data: follows, blocks, author snippets and their comments, reports,
book lends, families, and a few admin switches. In memory without MONGODB_URI, Mongo with it.

None of this is a Reader event: like reviews, it is public or shared content kept in its own
collections, and it can grow far faster than a member's own history. Members are stored by their
Auth0 `sub`, which never leaves drexapi: the API shows usernames and public ids instead.

Each store sits on `_Coll`, a small slice of a Mongo collection's interface that also runs in memory
(equality plus $in / $nin / $ne / $gt / $gte / $lt / $lte / $exists), so the logic is written once.
"""

import secrets
from datetime import datetime, timezone
from functools import lru_cache
from uuid import uuid4

from infrastructure.config import get_settings


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


# --- the collection layer ---

_MISSING = object()


def _match_one(value, cond) -> bool:
	if isinstance(cond, dict) and cond and all(k.startswith("$") for k in cond):
		for op, arg in cond.items():
			if op == "$in" and value not in arg:
				return False
			if op == "$nin" and value in arg:
				return False
			if op == "$ne" and value == arg:
				return False
			if op == "$exists" and (value is not _MISSING) != bool(arg):
				return False
			if op in ("$gt", "$gte", "$lt", "$lte"):
				if value is _MISSING or value is None:
					return False
				if op == "$gt" and not value > arg:
					return False
				if op == "$gte" and not value >= arg:
					return False
				if op == "$lt" and not value < arg:
					return False
				if op == "$lte" and not value <= arg:
					return False
		return True
	return (None if value is _MISSING else value) == cond


def _matches(doc: dict, q: dict) -> bool:
	return all(_match_one(doc.get(k, _MISSING), cond) for k, cond in q.items())


class _MemColl:
	def __init__(self) -> None:
		self._docs: dict[str, dict] = {}

	def insert(self, doc: dict) -> None:
		if doc["id"] in self._docs:
			raise KeyError(doc["id"])
		self._docs[doc["id"]] = dict(doc)

	def upsert(self, doc: dict) -> None:
		self._docs[doc["id"]] = dict(doc)

	def get(self, did: str) -> dict | None:
		d = self._docs.get(did)
		return dict(d) if d else None

	def find(self, q: dict, sort: list[tuple[str, int]] | None = None, skip: int = 0, limit: int = 0) -> list[dict]:
		rows = [dict(d) for d in self._docs.values() if _matches(d, q)]
		for field, direction in reversed(sort or []):
			rows.sort(key=lambda d: (d.get(field) is not None, d.get(field) or ""), reverse=direction < 0)
		rows = rows[skip:]
		return rows[:limit] if limit else rows

	def count(self, q: dict) -> int:
		return sum(1 for d in self._docs.values() if _matches(d, q))

	def update_one(self, q: dict, fields: dict) -> bool:
		for d in self._docs.values():
			if _matches(d, q):
				d.update(fields)
				return True
		return False

	def update_many(self, q: dict, fields: dict) -> int:
		n = 0
		for d in self._docs.values():
			if _matches(d, q):
				d.update(fields)
				n += 1
		return n

	def inc(self, did: str, field: str, by: int) -> None:
		d = self._docs.get(did)
		if d is not None:
			d[field] = d.get(field, 0) + by

	def delete_many(self, q: dict) -> int:
		gone = [k for k, d in self._docs.items() if _matches(d, q)]
		for k in gone:
			del self._docs[k]
		return len(gone)


def _mq(q: dict) -> dict:
	"""Docs keep their id as both `id` and Mongo's `_id`: query the indexed one."""
	return {("_id" if k == "id" else k): v for k, v in q.items()}


class _MongoColl:
	def __init__(self, name: str, indexes: list[tuple[list[tuple[str, int]], dict]]) -> None:
		from infrastructure.persistence.bookd import _mongo_db

		s = get_settings()
		self._c = _mongo_db(s.mongo_uri, s.mongo_db)[name]
		for keys, opts in indexes:
			self._c.create_index(keys, **opts)

	def insert(self, doc: dict) -> None:
		self._c.insert_one({"_id": doc["id"], **doc})

	def upsert(self, doc: dict) -> None:
		self._c.replace_one({"_id": doc["id"]}, {"_id": doc["id"], **doc}, upsert=True)

	def get(self, did: str) -> dict | None:
		return self._c.find_one({"_id": did}, {"_id": 0})

	def find(self, q: dict, sort: list[tuple[str, int]] | None = None, skip: int = 0, limit: int = 0) -> list[dict]:
		cur = self._c.find(_mq(q), {"_id": 0})
		if sort:
			cur = cur.sort(sort)
		return list(cur.skip(skip).limit(limit))

	def count(self, q: dict) -> int:
		return self._c.count_documents(_mq(q))

	def update_one(self, q: dict, fields: dict) -> bool:
		return self._c.update_one(_mq(q), {"$set": fields}).matched_count > 0

	def update_many(self, q: dict, fields: dict) -> int:
		return self._c.update_many(_mq(q), {"$set": fields}).modified_count

	def inc(self, did: str, field: str, by: int) -> None:
		self._c.update_one({"_id": did}, {"$inc": {field: by}})

	def delete_many(self, q: dict) -> int:
		return self._c.delete_many(_mq(q)).deleted_count


def _coll(name: str, indexes: list[tuple[list[tuple[str, int]], dict]]):
	return _MongoColl(name, indexes) if get_settings().mongo_uri else _MemColl()


ASC, DESC = 1, -1


# --- follows ---


class FollowStore:
	"""Who follows which author: one doc per (follower, author)."""

	def __init__(self) -> None:
		self._c = _coll("bookd_follows", [
			([("author", ASC), ("at", DESC)], {}),
			([("follower", ASC), ("at", DESC)], {}),
		])

	@staticmethod
	def _id(follower: str, author: str) -> str:
		return f"{follower}|{author}"

	def follow(self, follower: str, author: str) -> None:
		self._c.upsert({"id": self._id(follower, author), "follower": follower, "author": author, "at": _now()})

	def unfollow(self, follower: str, author: str) -> None:
		self._c.delete_many({"id": self._id(follower, author)})

	def is_following(self, follower: str, author: str) -> bool:
		return self._c.get(self._id(follower, author)) is not None

	def count_followers(self, author: str) -> int:
		return self._c.count({"author": author})

	def count_following(self, follower: str) -> int:
		return self._c.count({"follower": follower})

	def followers(self, author: str, offset: int, limit: int) -> list[dict]:
		return self._c.find({"author": author}, [("at", DESC)], offset, limit)

	def following(self, follower: str, offset: int = 0, limit: int = 0) -> list[dict]:
		return self._c.find({"follower": follower}, [("at", DESC)], offset, limit)

	def delete_all(self, sub: str) -> None:
		self._c.delete_many({"follower": sub})
		self._c.delete_many({"author": sub})


# --- blocks ---


class BlockStore:
	"""An author's blocks: the blocked member can't follow them or comment on their snippets."""

	def __init__(self) -> None:
		self._c = _coll("bookd_blocks", [([("blocker", ASC), ("at", DESC)], {})])

	@staticmethod
	def _id(blocker: str, blocked: str) -> str:
		return f"{blocker}|{blocked}"

	def block(self, blocker: str, blocked: str) -> None:
		self._c.upsert({"id": self._id(blocker, blocked), "blocker": blocker, "blocked": blocked, "at": _now()})

	def unblock(self, blocker: str, blocked: str) -> None:
		self._c.delete_many({"id": self._id(blocker, blocked)})

	def is_blocked(self, blocker: str, blocked: str) -> bool:
		return self._c.get(self._id(blocker, blocked)) is not None

	def blocked_by(self, blocker: str, offset: int, limit: int) -> list[dict]:
		return self._c.find({"blocker": blocker}, [("at", DESC)], offset, limit)

	def delete_all(self, sub: str) -> None:
		self._c.delete_many({"blocker": sub})
		self._c.delete_many({"blocked": sub})


# --- snippets ---


class SnippetStore:
	"""An author's short text updates: {id, author (sub), text, working_title, book, comments_open,
	comment_count, created_at, edited_at, removed (by an admin)}."""

	def __init__(self) -> None:
		self._c = _coll("bookd_snippets", [([("author", ASC), ("created_at", DESC)], {})])

	def add(self, doc: dict) -> dict:
		doc = {"id": uuid4().hex, "comment_count": 0, "edited_at": None, "removed": False, "created_at": _now(), **doc}
		self._c.insert(doc)
		return doc

	def get(self, sid: str) -> dict | None:
		return self._c.get(sid)

	def update(self, sid: str, fields: dict) -> dict | None:
		self._c.update_one({"id": sid}, fields)
		return self._c.get(sid)

	def by_author(self, author: str, offset: int, limit: int) -> list[dict]:
		return self._c.find({"author": author, "removed": False}, [("created_at", DESC)], offset, limit)

	def count_by_author(self, author: str) -> int:
		return self._c.count({"author": author, "removed": False})

	def feed(self, authors: list[str], before: str | None, limit: int) -> list[dict]:
		if not authors:
			return []
		q: dict = {"author": {"$in": authors}, "removed": False}
		if before:
			q["created_at"] = {"$lt": before}
		return self._c.find(q, [("created_at", DESC)], 0, limit)

	def add_comments(self, sid: str, by: int) -> None:
		self._c.inc(sid, "comment_count", by)

	def delete(self, sid: str) -> None:
		self._c.delete_many({"id": sid})

	def ids_by_author(self, author: str) -> list[str]:
		return [d["id"] for d in self._c.find({"author": author})]

	def delete_all(self, author: str) -> None:
		self._c.delete_many({"author": author})


# --- comments ---


class CommentStore:
	"""Comments on snippets: {id, snippet, snippet_author, sub, commenter (name/username/avatar
	snapshot), text, created_at, removed}."""

	def __init__(self) -> None:
		self._c = _coll("bookd_comments", [
			([("snippet", ASC), ("created_at", ASC)], {}),
			([("sub", ASC)], {}),
		])

	def add(self, doc: dict) -> dict:
		doc = {"id": uuid4().hex, "removed": False, "created_at": _now(), **doc}
		self._c.insert(doc)
		return doc

	def get(self, cid: str) -> dict | None:
		return self._c.get(cid)

	def for_snippet(self, snippet: str, offset: int, limit: int) -> list[dict]:
		return self._c.find({"snippet": snippet, "removed": False}, [("created_at", ASC)], offset, limit)

	def set_removed(self, cid: str) -> None:
		self._c.update_one({"id": cid}, {"removed": True})

	def delete(self, cid: str) -> None:
		self._c.delete_many({"id": cid})

	def set_commenter(self, sub: str, commenter: dict) -> None:
		self._c.update_many({"sub": sub}, {"commenter": commenter})

	def delete_for_snippets(self, snippet_ids: list[str]) -> None:
		if snippet_ids:
			self._c.delete_many({"snippet": {"$in": snippet_ids}})

	def delete_by(self, sub: str) -> dict[str, int]:
		"""Delete every comment `sub` wrote. Returns {snippet id: comments removed} so the snippets'
		counts can follow."""
		rows = self._c.find({"sub": sub, "removed": False})
		out: dict[str, int] = {}
		for r in rows:
			out[r["snippet"]] = out.get(r["snippet"], 0) + 1
		self._c.delete_many({"sub": sub})
		return out


# --- reports ---


class ReportStore:
	"""Reports of snippets, comments and profiles, for the admin queue: {id, kind, target, reporter,
	reason, note, status (open / removed / dismissed), created_at, resolved_at}."""

	def __init__(self) -> None:
		self._c = _coll("bookd_reports", [([("status", ASC), ("created_at", DESC)], {})])

	def add(self, doc: dict) -> dict:
		doc = {"id": uuid4().hex, "status": "open", "created_at": _now(), "resolved_at": None, **doc}
		self._c.insert(doc)
		return doc

	def get(self, rid: str) -> dict | None:
		return self._c.get(rid)

	def page(self, status: str | None, offset: int, limit: int) -> tuple[list[dict], int]:
		q = {"status": status} if status else {}
		return self._c.find(q, [("created_at", DESC)], offset, limit), self._c.count(q)

	def resolve(self, rid: str, status: str) -> dict | None:
		self._c.update_one({"id": rid}, {"status": status, "resolved_at": _now()})
		return self._c.get(rid)

	def resolve_target(self, kind: str, target: str, status: str) -> None:
		"""Close every open report of one snippet, comment or profile."""
		self._c.update_many({"kind": kind, "target": target, "status": "open"}, {"status": status, "resolved_at": _now()})

	def open_count(self) -> int:
		return self._c.count({"status": "open"})

	def forget_reporter(self, sub: str) -> None:
		"""A deleted account's reports stay for the moderation record, without who sent them."""
		self._c.update_many({"reporter": sub}, {"reporter": None})


# --- lends ---


class LendStore:
	"""A paid member lends one book: a link anyone signed in may claim once. Claimed, it opens the
	book in full for the claimer until `expires_at`. {id (the link's token), lender, book, period
	("2026-12", what it counts against), created_at, claim_by, recipient, claimed_at, expires_at}."""

	def __init__(self) -> None:
		self._c = _coll("bookd_lends", [
			([("lender", ASC), ("period", ASC)], {}),
			([("recipient", ASC), ("book", ASC), ("expires_at", DESC)], {}),
		])

	def add(self, lender: str, book: str, period: str, claim_by: str) -> dict:
		doc = {
			"id": secrets.token_urlsafe(12), "lender": lender, "book": book, "period": period,
			"created_at": _now(), "claim_by": claim_by, "recipient": None, "claimed_at": None, "expires_at": None,
		}
		self._c.insert(doc)
		return doc

	def get(self, lid: str) -> dict | None:
		return self._c.get(lid)

	def claim(self, lid: str, recipient: str, at: str, expires_at: str) -> bool:
		"""Give the lend to `recipient` unless someone claimed it first."""
		return self._c.update_one(
			{"id": lid, "recipient": None},
			{"recipient": recipient, "claimed_at": at, "expires_at": expires_at},
		)

	def count_period(self, lender: str, period: str) -> int:
		return self._c.count({"lender": lender, "period": period})

	def by_lender(self, lender: str, offset: int, limit: int) -> list[dict]:
		return self._c.find({"lender": lender}, [("created_at", DESC)], offset, limit)

	def received(self, recipient: str, now: str) -> list[dict]:
		return self._c.find({"recipient": recipient, "expires_at": {"$gt": now}}, [("expires_at", DESC)])

	def active_for(self, recipient: str, book: str, now: str) -> bool:
		return self._c.count({"recipient": recipient, "book": book, "expires_at": {"$gt": now}}) > 0

	def delete_all(self, sub: str) -> None:
		self._c.delete_many({"lender": sub})
		self._c.delete_many({"recipient": sub})


# --- families ---


class FamilyStore:
	"""Family Gold: the payer's family {id = owner sub, code, created_at}, and each member's
	membership {id = member sub, family (owner sub, or None after leaving), joined_at,
	last_joined_at, last_family}. Memberships outlive leaving, to enforce FAMILY_REJOIN_DAYS."""

	def __init__(self) -> None:
		self._families = _coll("bookd_families", [([("code", ASC)], {"unique": True, "sparse": True})])
		self._members = _coll("bookd_family_members", [([("family", ASC), ("joined_at", ASC)], {})])

	# the family

	def family(self, owner: str) -> dict | None:
		return self._families.get(owner)

	def by_code(self, code: str) -> dict | None:
		rows = self._families.find({"code": code}, limit=1)
		return rows[0] if rows else None

	def set_code(self, owner: str, code: str) -> dict:
		existing = self._families.get(owner)
		doc = {"id": owner, "owner": owner, "code": code, "created_at": (existing or {}).get("created_at") or _now()}
		self._families.upsert(doc)
		return doc

	def delete_family(self, owner: str) -> None:
		self._families.delete_many({"id": owner})
		self._members.update_many({"family": owner}, {"family": None, "joined_at": None})

	# memberships

	def membership(self, sub: str) -> dict | None:
		return self._members.get(sub)

	def members(self, owner: str) -> list[dict]:
		return self._members.find({"family": owner}, [("joined_at", ASC)])

	def count_members(self, owner: str) -> int:
		return self._members.count({"family": owner})

	def join(self, sub: str, owner: str, at: str) -> None:
		self._members.upsert({
			"id": sub, "sub": sub, "family": owner, "joined_at": at, "last_joined_at": at, "last_family": owner,
		})

	def leave(self, sub: str) -> None:
		self._members.update_one({"id": sub}, {"family": None, "joined_at": None})

	def delete_member(self, sub: str) -> None:
		self._members.delete_many({"id": sub})


# --- admin switches ---


class FlagStore:
	"""Small admin settings that take effect at once, e.g. comments_enabled."""

	def __init__(self) -> None:
		self._c = _coll("bookd_flags", [])

	def get(self, name: str, default):
		d = self._c.get(name)
		return default if d is None else d["value"]

	def set(self, name: str, value) -> None:
		self._c.upsert({"id": name, "value": value, "updated_at": _now()})


# --- selection ---

_override: dict | None = None


def use_memory_social_stores(on: bool = True) -> None:
	"""Force fresh in-memory stores (tests). Call with False to go back to settings."""
	global _override
	if not on:
		_override = None
		return
	_override = {}
	for name, cls in _CLASSES.items():
		store = cls.__new__(cls)
		for attr in ("_c", "_families", "_members"):
			if attr in _ATTRS[name]:
				setattr(store, attr, _MemColl())
		_override[name] = store


_CLASSES = {
	"follows": FollowStore, "blocks": BlockStore, "snippets": SnippetStore, "comments": CommentStore,
	"reports": ReportStore, "lends": LendStore, "families": FamilyStore, "flags": FlagStore,
}
_ATTRS = {name: ("_families", "_members") if name == "families" else ("_c",) for name in _CLASSES}


@lru_cache
def _store(name: str):
	return _CLASSES[name]()


def _get(name: str):
	return _override[name] if _override is not None else _store(name)


def get_follow_store() -> FollowStore:
	return _get("follows")


def get_block_store() -> BlockStore:
	return _get("blocks")


def get_snippet_store() -> SnippetStore:
	return _get("snippets")


def get_comment_store() -> CommentStore:
	return _get("comments")


def get_report_store() -> ReportStore:
	return _get("reports")


def get_lend_store() -> LendStore:
	return _get("lends")


def get_family_store() -> FamilyStore:
	return _get("families")


def get_flag_store() -> FlagStore:
	return _get("flags")
