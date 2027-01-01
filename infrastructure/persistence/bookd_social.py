"""bookd's social and sharing data: follows, blocks, snippets and their comments, reactions, reports,
suspensions, book lends, families and their add requests, and a few admin switches. In memory
without MONGODB_URI, Mongo with it.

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

	def insert_new(self, doc: dict) -> bool:
		"""Insert unless a doc with this id exists. True when it went in."""
		if doc["id"] in self._docs:
			return False
		self._docs[doc["id"]] = dict(doc)
		return True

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

	def tally(self, doc: dict, by: dict[str, int]) -> None:
		"""Add to a doc's numbers, starting it from `doc` when it isn't there yet. `doc` holds none of the
		fields in `by`."""
		d = self._docs.setdefault(doc["id"], dict(doc))
		for field, n in by.items():
			d[field] = d.get(field, 0) + n

	def sums(self, q: dict, by: tuple[str, ...], fields: tuple[str, ...]) -> list[dict]:
		"""`fields` added up over the docs that match: a row for each different set of `by` values."""
		out: dict[tuple, dict] = {}
		for d in self._docs.values():
			if _matches(d, q):
				key = tuple(d.get(k) for k in by)
				row = out.setdefault(key, dict(zip(by, key)) | dict.fromkeys(fields, 0))
				for f in fields:
					row[f] += d.get(f) or 0
		return list(out.values())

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

	def insert_new(self, doc: dict) -> bool:
		"""Insert unless a doc with this id exists. True when it went in. The _id index makes it
		atomic: two requests racing can't both insert."""
		from pymongo.errors import DuplicateKeyError

		try:
			self._c.insert_one({"_id": doc["id"], **doc})
		except DuplicateKeyError:
			return False
		return True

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

	def tally(self, doc: dict, by: dict[str, int]) -> None:
		"""Add to a doc's numbers, starting it from `doc` when it isn't there yet. `doc` holds none of the
		fields in `by`."""
		from pymongo.errors import DuplicateKeyError

		try:
			self._c.update_one({"_id": doc["id"]}, {"$inc": by, "$setOnInsert": doc}, upsert=True)
		except DuplicateKeyError:
			# Another request started it at the same moment.
			self._c.update_one({"_id": doc["id"]}, {"$inc": by})

	def sums(self, q: dict, by: tuple[str, ...], fields: tuple[str, ...]) -> list[dict]:
		"""`fields` added up over the docs that match: a row for each different set of `by` values."""
		rows = self._c.aggregate([
			{"$match": _mq(q)},
			{"$group": {"_id": {k: f"${k}" for k in by}, **{f: {"$sum": f"${f}"} for f in fields}}},
		])
		return [{k: r["_id"].get(k) for k in by} | {f: r[f] for f in fields} for r in rows]

	def delete_many(self, q: dict) -> int:
		return self._c.delete_many(_mq(q)).deleted_count


def _coll(name: str, indexes: list[tuple[list[tuple[str, int]], dict]]):
	return _MongoColl(name, indexes) if get_settings().mongo_uri else _MemColl()


ASC, DESC = 1, -1


# --- follows ---


class FollowStore:
	"""Who follows whom: one doc per (follower, author). `author` is the member followed; the name
	dates from when only authors could be followed, and stored ids use it."""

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

	def end_outside(self, sub: str, keep: list[str]) -> None:
		"""End every follow between `sub` and anyone not in `keep`, both ways."""
		self._c.delete_many({"follower": sub, "author": {"$nin": keep}})
		self._c.delete_many({"author": sub, "follower": {"$nin": keep}})

	def delete_all(self, sub: str) -> None:
		self._c.delete_many({"follower": sub})
		self._c.delete_many({"author": sub})


# --- blocks ---


class BlockStore:
	"""Members' blocks: one doc per (blocker, blocked). A block hides both ways: neither sees,
	follows, reacts to or comments on the other."""

	def __init__(self) -> None:
		self._c = _coll("bookd_blocks", [
			([("blocker", ASC), ("at", DESC)], {}),
			# who blocked a member, for every feed page
			([("blocked", ASC)], {}),
		])

	@staticmethod
	def _id(blocker: str, blocked: str) -> str:
		return f"{blocker}|{blocked}"

	def block(self, blocker: str, blocked: str) -> None:
		self._c.upsert({"id": self._id(blocker, blocked), "blocker": blocker, "blocked": blocked, "at": _now()})

	def unblock(self, blocker: str, blocked: str) -> None:
		self._c.delete_many({"id": self._id(blocker, blocked)})

	def is_blocked(self, blocker: str, blocked: str) -> bool:
		return self._c.get(self._id(blocker, blocked)) is not None

	def between(self, a: str, b: str) -> bool:
		"""Either of them blocked the other."""
		return self.is_blocked(a, b) or self.is_blocked(b, a)

	def either(self, sub: str) -> set[str]:
		"""Everyone `sub` blocked or was blocked by."""
		out = {d["blocked"] for d in self._c.find({"blocker": sub})}
		return out | {d["blocker"] for d in self._c.find({"blocked": sub})}

	def blocked_by(self, blocker: str, offset: int, limit: int) -> list[dict]:
		return self._c.find({"blocker": blocker}, [("at", DESC)], offset, limit)

	def delete_all(self, sub: str) -> None:
		self._c.delete_many({"blocker": sub})
		self._c.delete_many({"blocked": sub})


# --- snippets ---


class SnippetStore:
	"""Snippets: {id, author (sub), kind, text, working_title, book, comments_open, comment_count,
	like_count, dislike_count, created_at, edited_at, removed (by an admin, or a deleted status),
	hidden (the author deactivated)}. kind is "post", "reading" or "published"; docs from before
	kinds are posts. A status has an id made from what it's about, so it posts once."""

	def __init__(self) -> None:
		self._c = _coll("bookd_snippets", [
			([("author", ASC), ("created_at", DESC)], {}),
			# the Everyone feed
			([("removed", ASC), ("hidden", ASC), ("created_at", DESC)], {}),
		])

	@staticmethod
	def _fresh(doc: dict) -> dict:
		return {
			"id": uuid4().hex, "kind": "post", "comment_count": 0, "like_count": 0, "dislike_count": 0,
			"edited_at": None, "removed": False, "created_at": _now(), **doc,
		}

	def add(self, doc: dict) -> dict:
		doc = self._fresh(doc)
		self._c.insert(doc)
		return doc

	def add_once(self, doc: dict) -> dict | None:
		"""Insert a doc with its id set (a status) unless that id exists, deleted statuses included.
		Returns the doc, or None when it was there already."""
		doc = self._fresh(doc)
		return doc if self._c.insert_new(doc) else None

	def get(self, sid: str) -> dict | None:
		return self._c.get(sid)

	def get_many(self, ids: list[str]) -> dict[str, dict]:
		return {d["id"]: d for d in self._c.find({"id": {"$in": ids}})} if ids else {}

	def update(self, sid: str, fields: dict) -> dict | None:
		self._c.update_one({"id": sid}, fields)
		return self._c.get(sid)

	def by_author(self, author: str, offset: int, limit: int) -> list[dict]:
		return self._c.find({"author": author, "removed": False, "hidden": {"$ne": True}}, [("created_at", DESC)], offset, limit)

	def count_by_author(self, author: str) -> int:
		return self._c.count({"author": author, "removed": False, "hidden": {"$ne": True}})

	def set_hidden(self, author: str, hidden: bool) -> None:
		"""Deactivation hides the author's snippets; reactivation brings them back."""
		self._c.update_many({"author": author}, {"hidden": hidden})

	def feed(self, authors: list[str], before: str | None, limit: int) -> list[dict]:
		if not authors:
			return []
		q: dict = {"author": {"$in": authors}, "removed": False, "hidden": {"$ne": True}}
		if before:
			q["created_at"] = {"$lt": before}
		return self._c.find(q, [("created_at", DESC)], 0, limit)

	def timeline(self, exclude: list[str], before: str | None, limit: int) -> list[dict]:
		"""Every shown snippet, newest first, but those by `exclude`."""
		q: dict = {"removed": False, "hidden": {"$ne": True}}
		if exclude:
			q["author"] = {"$nin": exclude}
		if before:
			q["created_at"] = {"$lt": before}
		return self._c.find(q, [("created_at", DESC)], 0, limit)

	def count_since(self, author: str, kind: str, since: str) -> int:
		"""Snippets of one kind the author got since `since`, deleted ones included."""
		return self._c.count({"author": author, "kind": kind, "created_at": {"$gte": since}})

	def add_comments(self, sid: str, by: int) -> None:
		self._c.inc(sid, "comment_count", by)

	def add_likes(self, sid: str, by: int) -> None:
		self._c.inc(sid, "like_count", by)

	def set_counts(self, sid: str, likes: int, dislikes: int) -> None:
		"""Write recounted totals whole: a stale count corrects itself on the next reaction."""
		self._c.update_one({"id": sid}, {"like_count": likes, "dislike_count": dislikes})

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

	def for_snippet(self, snippet: str, offset: int, limit: int, exclude: list[str] | None = None) -> list[dict]:
		"""Shown comments, oldest first, but those by `exclude`."""
		q: dict = {"snippet": snippet, "removed": False, "hidden": {"$ne": True}}
		if exclude:
			q["sub"] = {"$nin": exclude}
		return self._c.find(q, [("created_at", ASC)], offset, limit)

	def set_hidden(self, sub: str, hidden: bool) -> None:
		"""Deactivation hides the member's comments; the snippets' counts stay as they were."""
		self._c.update_many({"sub": sub}, {"hidden": hidden})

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

	def count_about(self, sub: str) -> dict[str, int]:
		"""Reports of a member's profile, snippets, comments and books, by status."""
		return {s: self._c.count({"target_sub": sub, "status": s}) for s in ("open", "removed", "dismissed")}

	def forget_reporter(self, sub: str) -> None:
		"""A deleted account's reports stay for the moderation record, without who sent them."""
		self._c.update_many({"reporter": sub}, {"reporter": None})


# --- lends ---


class LendStore:
	"""Lends from before lending ended: a link for one book that one member claimed. Claimed, it
	opens the book in full for the claimer until `expires_at`; nobody makes or claims new ones. {id (the link's token), lender, book, period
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
	"""Families: the owner's family {id = owner sub, code, created_at, member_books (how members get
	books: ask / add / off; missing until the owner picks)}, and each member's membership {id =
	member sub, family (owner sub, or None after leaving), joined_at, last_joined_at, last_family,
	child, controls {feed, post, approve_adds}, role ("manager", else a member)}. Memberships outlive
	leaving, to enforce FAMILY_REJOIN_DAYS; leaving, removal and a family's end reset child, controls
	and role."""

	_LEFT = {"family": None, "joined_at": None, "child": False, "controls": None, "role": None}

	def __init__(self) -> None:
		self._families = _coll("bookd_families", [([("code", ASC)], {"unique": True, "sparse": True})])
		self._members = _coll("bookd_family_members", [
			([("family", ASC), ("joined_at", ASC)], {}),
			# every child, for the Everyone feed's exclusions
			([("child", ASC)], {}),
		])

	# the family

	def family(self, owner: str) -> dict | None:
		return self._families.get(owner)

	def by_code(self, code: str) -> dict | None:
		rows = self._families.find({"code": code}, limit=1)
		return rows[0] if rows else None

	def set_code(self, owner: str, code: str) -> dict:
		existing = self._families.get(owner) or {}
		doc = {**existing, "id": owner, "owner": owner, "code": code, "created_at": existing.get("created_at") or _now()}
		self._families.upsert(doc)
		return doc

	def set_member_books(self, owner: str, how: str) -> None:
		self._families.update_one({"id": owner}, {"member_books": how})

	def delete_family(self, owner: str) -> None:
		self._families.delete_many({"id": owner})
		self._members.update_many({"family": owner}, self._LEFT)

	# memberships

	def membership(self, sub: str) -> dict | None:
		return self._members.get(sub)

	def memberships(self, subs: list[str]) -> dict[str, dict]:
		return {d["id"]: d for d in self._members.find({"id": {"$in": subs}})} if subs else {}

	def children(self) -> list[tuple[str, str]]:
		"""(child sub, family owner) for every child in a family."""
		return [(d["sub"], d["family"]) for d in self._members.find({"child": True}) if d.get("family")]

	def members(self, owner: str) -> list[dict]:
		return self._members.find({"family": owner}, [("joined_at", ASC)])

	def count_members(self, owner: str) -> int:
		return self._members.count({"family": owner})

	def join(self, sub: str, owner: str, at: str) -> None:
		self._members.upsert({
			"id": sub, "sub": sub, "family": owner, "joined_at": at, "last_joined_at": at, "last_family": owner,
			"child": False, "controls": None, "role": None,
		})

	def set_role(self, sub: str, role: str | None) -> None:
		"""role: "manager", or None for a member."""
		self._members.update_one({"id": sub}, {"role": role})

	def leave(self, sub: str) -> None:
		self._members.update_one({"id": sub}, self._LEFT)

	def set_child(self, sub: str, child: bool, controls: dict | None) -> None:
		self._members.update_one({"id": sub}, {"child": child, "controls": controls if child else None})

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


# --- likes ---


class LikeStore:
	"""What members liked or disliked: one doc per (sub, kind, target), so a member holds one
	reaction at most. kind "book" targets a slug, "snippet" a snippet id. `value` is "like" or
	"dislike"; docs without it are likes from before dislikes. Only the member sees their own;
	everyone sees the counts."""

	def __init__(self) -> None:
		self._c = _coll("bookd_likes", [
			([("sub", ASC), ("kind", ASC), ("at", DESC)], {}),
			([("kind", ASC), ("target", ASC)], {}),
		])

	@staticmethod
	def _id(sub: str, kind: str, target: str) -> str:
		return f"{sub}|{kind}|{target}"

	def like(self, sub: str, kind: str, target: str) -> bool:
		"""True when this is a new like."""
		if self.is_liked(sub, kind, target):
			return False
		self._c.upsert({"id": self._id(sub, kind, target), "sub": sub, "kind": kind, "target": target, "at": _now()})
		return True

	def unlike(self, sub: str, kind: str, target: str) -> bool:
		"""True when there was a like to take back."""
		return self._c.delete_many({"id": self._id(sub, kind, target)}) > 0

	def react(self, sub: str, kind: str, target: str, value: str | None) -> None:
		"""Set the member's reaction ("like" or "dislike"), or take it back with None. Switching
		overwrites the one doc. The same reaction again keeps its time, so liked lists keep order."""
		rid = self._id(sub, kind, target)
		if value is None:
			self._c.delete_many({"id": rid})
			return
		old = self._c.get(rid)
		if old and (old.get("value") or "like") == value:
			return
		self._c.upsert({"id": rid, "sub": sub, "kind": kind, "target": target, "value": value, "at": _now()})

	def reaction(self, sub: str, kind: str, target: str) -> str | None:
		d = self._c.get(self._id(sub, kind, target))
		return (d.get("value") or "like") if d else None

	def reactions(self, sub: str, kind: str, targets: list[str]) -> dict[str, str]:
		"""The member's reactions to a page of targets, in one query."""
		if not targets:
			return {}
		ids = [self._id(sub, kind, t) for t in targets]
		return {d["target"]: d.get("value") or "like" for d in self._c.find({"id": {"$in": ids}})}

	def is_liked(self, sub: str, kind: str, target: str) -> bool:
		d = self._c.get(self._id(sub, kind, target))
		return d is not None and d.get("value") != "dislike"

	def count(self, kind: str, target: str) -> int:
		"""Likes ($ne also matches docs without a value)."""
		return self._c.count({"kind": kind, "target": target, "value": {"$ne": "dislike"}})

	def count_dislikes(self, kind: str, target: str) -> int:
		return self._c.count({"kind": kind, "target": target, "value": "dislike"})

	def like_counts(self, kind: str) -> dict[str, int]:
		"""{target: likes} over every target of `kind`, for the library's popularity (cached there)."""
		out: dict[str, int] = {}
		for d in self._c.find({"kind": kind, "value": {"$ne": "dislike"}}):
			out[d["target"]] = out.get(d["target"], 0) + 1
		return out

	def by_sub(self, sub: str, kind: str, offset: int, limit: int) -> list[dict]:
		"""The member's likes, newest first; dislikes stay out."""
		return self._c.find({"sub": sub, "kind": kind, "value": {"$ne": "dislike"}}, [("at", DESC)], offset, limit)

	def delete_target(self, kind: str, target: str) -> None:
		self._c.delete_many({"kind": kind, "target": target})

	def delete_targets(self, kind: str, targets: list[str]) -> None:
		if targets:
			self._c.delete_many({"kind": kind, "target": {"$in": targets}})

	def delete_all(self, sub: str) -> list[dict]:
		"""Forget every like and dislike `sub` gave. Returns them, so counts kept elsewhere can follow."""
		rows = self._c.find({"sub": sub})
		self._c.delete_many({"sub": sub})
		return rows


# --- suspensions ---


class SuspensionStore:
	"""Members an admin suspended: they can't post, comment or follow, and nobody sees their
	snippets or comments. {id = sub, sub, at}. Kept when the member erases their account, as
	reports are, so deleting and coming back doesn't lift it."""

	def __init__(self) -> None:
		self._c = _coll("bookd_suspensions", [])

	def suspend(self, sub: str) -> None:
		if self._c.get(sub) is None:
			self._c.upsert({"id": sub, "sub": sub, "at": _now()})

	def lift(self, sub: str) -> None:
		self._c.delete_many({"id": sub})

	def get(self, sub: str) -> dict | None:
		return self._c.get(sub)

	def is_suspended(self, sub: str) -> bool:
		return self._c.get(sub) is not None

	def among(self, subs: list[str]) -> set[str]:
		return {d["sub"] for d in self._c.find({"id": {"$in": subs}})} if subs else set()

	def subs(self) -> list[str]:
		"""Every suspended member. Few enough to send whole in a feed query's $nin."""
		return [d["sub"] for d in self._c.find({})]


# --- add requests ---


class AddRequestStore:
	"""Asks to add a book, for whoever runs the Duo or Family to approve: {id = child sub|book, owner,
	child, book, status (pending / approved / denied), created_at, decided_at}. `child` is whoever
	asked: only children did at first, and any member can now (sharing.add_rule). The id holds a
	sub, so it never leaves drexapi: the API names a request by the asker's member id and slug."""

	def __init__(self) -> None:
		self._c = _coll("bookd_add_requests", [
			([("owner", ASC), ("status", ASC), ("created_at", DESC)], {}),
			([("child", ASC), ("created_at", DESC)], {}),
		])

	@staticmethod
	def _id(child: str, book: str) -> str:
		return f"{child}|{book}"

	def get(self, child: str, book: str) -> dict | None:
		return self._c.get(self._id(child, book))

	def ask(self, child: str, owner: str, book: str, at: str) -> dict:
		doc = {
			"id": self._id(child, book), "owner": owner, "child": child, "book": book, "status": "pending",
			"created_at": at, "decided_at": None,
		}
		self._c.upsert(doc)
		return doc

	def pending(self, owner: str, since: str) -> list[dict]:
		"""The owner's asks still waiting, newest first; older than `since` have lapsed."""
		return self._c.find({"owner": owner, "status": "pending", "created_at": {"$gte": since}}, [("created_at", DESC)])

	def asked_by(self, child: str, books: list[str], since: str) -> set[str]:
		"""Which of `books` this member asked for and still waits on."""
		if not books:
			return set()
		ids = [self._id(child, b) for b in books]
		return {d["book"] for d in self._c.find({"id": {"$in": ids}, "status": "pending", "created_at": {"$gte": since}})}

	def count_asked(self, child: str, since: str) -> int:
		return self._c.count({"child": child, "created_at": {"$gte": since}})

	def decide(self, child: str, book: str, status: str) -> None:
		self._c.update_one({"id": self._id(child, book)}, {"status": status, "decided_at": _now()})

	def drop_pending(self, child: str) -> None:
		"""The child's waiting asks go, e.g. when they stop being a child or leave the family."""
		self._c.delete_many({"child": child, "status": "pending"})

	def delete_all(self, sub: str) -> None:
		"""Every ask where `sub` is the child or the owner."""
		self._c.delete_many({"child": sub})
		self._c.delete_many({"owner": sub})


# --- shared books ---


class SharedBookStore:
	"""Books members of a Duo or Family share with their group: {id = sub|book, sub, book, at}. A
	share counts only while the sharer is in a Duo or Family and the book is in their Library; the
	readers of this store check both."""

	def __init__(self) -> None:
		self._c = _coll("bookd_shared_books", [
			([("sub", ASC), ("at", DESC)], {}),
			([("book", ASC), ("sub", ASC)], {}),
		])

	@staticmethod
	def _id(sub: str, book: str) -> str:
		return f"{sub}|{book}"

	def share(self, sub: str, book: str) -> None:
		if not self._c.get(self._id(sub, book)):
			self._c.upsert({"id": self._id(sub, book), "sub": sub, "book": book, "at": _now()})

	def unshare(self, sub: str, book: str) -> None:
		self._c.delete_many({"id": self._id(sub, book)})

	def is_shared(self, sub: str, book: str) -> bool:
		return self._c.get(self._id(sub, book)) is not None

	def sharers(self, book: str, subs: list[str]) -> list[str]:
		"""Which of `subs` share `book`."""
		if not subs:
			return []
		return [d["sub"] for d in self._c.find({"book": book, "sub": {"$in": subs}})]

	def by_subs(self, subs: list[str]) -> list[dict]:
		"""Every share by any of `subs`, newest first."""
		if not subs:
			return []
		return self._c.find({"sub": {"$in": subs}}, [("at", DESC)])

	def delete_all(self, sub: str) -> None:
		self._c.delete_many({"sub": sub})


# --- library preferences ---


class LibraryPrefsStore:
	"""What a member told the welcome questions, and the shelves they pinned: {id = sub, sub,
	genres (genre slugs, in the order picked), languages (BCP-47 codes), pinned (catalog row ids,
	pinned first at the top), set_at}. Guests keep the same on their device."""

	def __init__(self) -> None:
		self._c = _coll("bookd_library_prefs", [])

	def get(self, sub: str) -> dict | None:
		return self._c.get(sub)

	def put(self, sub: str, genres: list[str], languages: list[str], pinned: list[str]) -> dict:
		doc = {"id": sub, "sub": sub, "genres": genres, "languages": languages, "pinned": pinned, "set_at": _now()}
		self._c.upsert(doc)
		return doc

	def delete(self, sub: str) -> None:
		self._c.delete_many({"id": sub})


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
	"likes": LikeStore, "suspensions": SuspensionStore, "add_requests": AddRequestStore,
	"shared_books": SharedBookStore, "library_prefs": LibraryPrefsStore,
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


def get_like_store() -> LikeStore:
	return _get("likes")


def get_suspension_store() -> SuspensionStore:
	return _get("suspensions")


def get_add_request_store() -> AddRequestStore:
	return _get("add_requests")


def get_shared_book_store() -> SharedBookStore:
	return _get("shared_books")


def get_library_prefs_store() -> LibraryPrefsStore:
	return _get("library_prefs")
