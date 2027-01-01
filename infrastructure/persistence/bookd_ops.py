"""bookd's operational data: usage events for the admin dashboard and the authors' studio charts
(each author sees only their own books, in aggregate), and messages people send
(DMCA notices, book requests, feedback), and where the landing page's pictures are. In memory without MONGODB_URI, Mongo with it.

Usage events are only sent by readers who agreed to them (and whose browser doesn't ask not to be
tracked). They carry no IP address and no account id: `uid` is a salted hash of the reader's id,
enough to count active readers and nothing more. Mongo deletes them after
Settings.bookd_events_days.
"""

import hashlib
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from uuid import uuid4

from infrastructure.config import get_settings


def _now() -> datetime:
	return datetime.now(timezone.utc)


def _day(at: datetime) -> str:
	return at.strftime("%Y-%m-%d")


# --- events ---


def reader_uid(sub: str) -> str:
	"""The pseudonymous id usage events carry for a signed-in reader: a salted hash of their sub.
	drexapi holds the salt, so it can find a reader's events again (to delete them with the account)."""
	salt = get_settings().bookd_events_salt
	return hashlib.sha256(f"{salt}:{sub}".encode()).hexdigest()[:20]


class InMemoryEventStore:
	def __init__(self) -> None:
		self._docs: list[dict] = []

	def add_many(self, events: list[dict]) -> None:
		at = _now()
		self._docs += [{**e, "at": at, "day": _day(at)} for e in events]

	def _since(self, days: int, books: list[str] | None = None) -> list[dict]:
		cut = _now() - timedelta(days=days)
		want = set(books) if books is not None else None
		return [d for d in self._docs if d["at"] >= cut and (want is None or d.get("book") in want)]

	def daily(self, days: int, books: list[str] | None = None) -> list[dict]:
		"""[{day, type, n}] for the last `days` days; only events on `books` when given."""
		c = Counter((d["day"], d["type"]) for d in self._since(days, books))
		return [{"day": k[0], "type": k[1], "n": n} for k, n in sorted(c.items())]

	def daily_readers(self, days: int, books: list[str] | None = None) -> list[dict]:
		"""[{day, n}]: distinct readers (uid) with any event each day (on `books`, when given)."""
		seen: dict[str, set] = {}
		for d in self._since(days, books):
			if d.get("uid"):
				seen.setdefault(d["day"], set()).add(d["uid"])
		return [{"day": k, "n": len(v)} for k, v in sorted(seen.items())]

	def readers(self, days: int, books: list[str] | None = None) -> int:
		return len({d["uid"] for d in self._since(days, books) if d.get("uid")})

	def reader_days(self, days: int, books: list[str] | None = None) -> list[list[str]]:
		"""Each distinct reader's active days (on `books`, when given), without the reader: enough to
		count readers over any span of days, such as a week."""
		seen: dict[str, set] = {}
		for d in self._since(days, books):
			if d.get("uid"):
				seen.setdefault(d["uid"], set()).add(d["day"])
		return [sorted(v) for v in seen.values()]

	def by_hour(self, days: int, types: list[str], offset: int = 0) -> list[dict]:
		"""[{weekday (0 Monday), hour, n}]: when events of `types` happened, on a clock `offset` minutes
		ahead of UTC."""
		c: Counter = Counter()
		for d in self._since(days):
			if d["type"] in types:
				at = d["at"] + timedelta(minutes=offset)
				c[(at.weekday(), at.hour)] += 1
		return [{"weekday": w, "hour": h, "n": n} for (w, h), n in sorted(c.items())]

	def top(self, days: int, field: str, types: list[str], limit: int, books: list[str] | None = None) -> list[dict]:
		"""[{key, n}]: the most common values of `field` among events of `types` (on `books`, when given)."""
		c = Counter(d.get(field) for d in self._since(days, books) if d["type"] in types and d.get(field))
		return [{"key": k, "n": n} for k, n in c.most_common(limit)]

	def delete_uid(self, uid: str) -> None:
		self._docs = [d for d in self._docs if d.get("uid") != uid]

	def counts_for_books(self, days: int, slugs: list[str], kind: str) -> dict[str, int]:
		want = set(slugs)
		c = Counter(d["book"] for d in self._since(days) if d["type"] == kind and d.get("book") in want)
		return dict(c)

	def book_counts(self, days: int, types: list[str], country: str | None = None) -> dict[str, dict[str, int]]:
		"""{book: {type: n}} over events of `types` (from `country` when given), for popularity."""
		out: dict[str, dict[str, int]] = {}
		for d in self._since(days):
			if d["type"] in types and d.get("book") and (country is None or d.get("country") == country):
				per = out.setdefault(d["book"], {})
				per[d["type"]] = per.get(d["type"], 0) + 1
		return out


class MongoEventStore:
	def __init__(self) -> None:
		from pymongo import ASCENDING

		from infrastructure.persistence.bookd import _mongo_db

		s = get_settings()
		self._coll = _mongo_db(s.mongo_uri, s.mongo_db)["bookd_events"]
		self._coll.create_index([("at", ASCENDING)], expireAfterSeconds=s.bookd_events_days * 86_400)
		self._coll.create_index([("type", ASCENDING), ("at", ASCENDING)])
		self._coll.create_index([("uid", ASCENDING)], sparse=True)
		# The studio's charts: one author's books over a window.
		self._coll.create_index([("book", ASCENDING), ("at", ASCENDING)], sparse=True)

	def delete_uid(self, uid: str) -> None:
		self._coll.delete_many({"uid": uid})

	def add_many(self, events: list[dict]) -> None:
		if events:
			at = _now()
			self._coll.insert_many([{**e, "at": at, "day": _day(at)} for e in events])

	def _match(self, days: int, books: list[str] | None = None, **extra) -> dict:
		if books is not None:
			extra["book"] = {"$in": books}
		return {"$match": {"at": {"$gte": _now() - timedelta(days=days)}, **extra}}

	def daily(self, days: int, books: list[str] | None = None) -> list[dict]:
		rows = self._coll.aggregate([
			self._match(days, books),
			{"$group": {"_id": {"day": "$day", "type": "$type"}, "n": {"$sum": 1}}},
			{"$sort": {"_id.day": 1}},
		])
		return [{"day": r["_id"]["day"], "type": r["_id"]["type"], "n": r["n"]} for r in rows]

	def daily_readers(self, days: int, books: list[str] | None = None) -> list[dict]:
		rows = self._coll.aggregate([
			self._match(days, books, uid={"$ne": None}),
			{"$group": {"_id": {"day": "$day", "uid": "$uid"}}},
			{"$group": {"_id": "$_id.day", "n": {"$sum": 1}}},
			{"$sort": {"_id": 1}},
		])
		return [{"day": r["_id"], "n": r["n"]} for r in rows]

	def readers(self, days: int, books: list[str] | None = None) -> int:
		rows = list(self._coll.aggregate([
			self._match(days, books, uid={"$ne": None}),
			{"$group": {"_id": "$uid"}},
			{"$count": "n"},
		]))
		return rows[0]["n"] if rows else 0

	def reader_days(self, days: int, books: list[str] | None = None) -> list[list[str]]:
		rows = self._coll.aggregate([
			self._match(days, books, uid={"$ne": None}),
			{"$group": {"_id": "$uid", "days": {"$addToSet": "$day"}}},
			{"$project": {"_id": 0, "days": 1}},
		])
		return [sorted(r["days"]) for r in rows]

	def by_hour(self, days: int, types: list[str], offset: int = 0) -> list[dict]:
		sign, m = ("-" if offset < 0 else "+"), abs(offset)
		at = {"date": "$at", "timezone": f"{sign}{m // 60:02d}:{m % 60:02d}"}
		rows = self._coll.aggregate([
			self._match(days, type={"$in": types}),
			{"$group": {"_id": {"w": {"$isoDayOfWeek": at}, "h": {"$hour": at}}, "n": {"$sum": 1}}},
			{"$sort": {"_id.w": 1, "_id.h": 1}},
		])
		return [{"weekday": r["_id"]["w"] - 1, "hour": r["_id"]["h"], "n": r["n"]} for r in rows]

	def top(self, days: int, field: str, types: list[str], limit: int, books: list[str] | None = None) -> list[dict]:
		rows = self._coll.aggregate([
			self._match(days, books, type={"$in": types}, **{field: {"$nin": [None, ""]}}),
			{"$group": {"_id": f"${field}", "n": {"$sum": 1}}},
			{"$sort": {"n": -1}},
			{"$limit": limit},
		])
		return [{"key": r["_id"], "n": r["n"]} for r in rows]

	def counts_for_books(self, days: int, slugs: list[str], kind: str) -> dict[str, int]:
		rows = self._coll.aggregate([
			self._match(days, slugs, type=kind),
			{"$group": {"_id": "$book", "n": {"$sum": 1}}},
		])
		return {r["_id"]: r["n"] for r in rows}

	def book_counts(self, days: int, types: list[str], country: str | None = None) -> dict[str, dict[str, int]]:
		extra: dict = {"type": {"$in": types}, "book": {"$nin": [None, ""]}}
		if country is not None:
			extra["country"] = country
		rows = self._coll.aggregate([
			self._match(days, **extra),
			{"$group": {"_id": {"book": "$book", "type": "$type"}, "n": {"$sum": 1}}},
		])
		out: dict[str, dict[str, int]] = {}
		for r in rows:
			out.setdefault(r["_id"]["book"], {})[r["_id"]["type"]] = r["n"]
		return out


# --- messages (DMCA, book requests, feedback) ---


class InMemoryMessageStore:
	def __init__(self) -> None:
		self._docs: dict[str, dict] = {}

	def add(self, doc: dict) -> dict:
		doc = {"id": uuid4().hex, "status": "new", "created_at": _now().isoformat(), **doc}
		self._docs[doc["id"]] = doc
		return dict(doc)

	def page(self, kind: str | None, status: str | None, offset: int, limit: int) -> tuple[list[dict], int]:
		rows = [
			dict(d) for d in self._docs.values()
			if (kind is None or d["kind"] == kind) and (status is None or d["status"] == status)
		]
		rows.sort(key=lambda d: d["created_at"], reverse=True)
		return rows[offset : offset + limit], len(rows)

	def set_status(self, mid: str, status: str) -> dict | None:
		d = self._docs.get(mid)
		if d is None:
			return None
		d["status"] = status
		return dict(d)

	def counts(self) -> dict[str, int]:
		return dict(Counter(d["kind"] for d in self._docs.values() if d["status"] == "new"))


class MongoMessageStore:
	def __init__(self) -> None:
		from pymongo import ASCENDING, DESCENDING

		from infrastructure.persistence.bookd import _mongo_db

		s = get_settings()
		self._coll = _mongo_db(s.mongo_uri, s.mongo_db)["bookd_messages"]
		self._coll.create_index([("kind", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)])

	def add(self, doc: dict) -> dict:
		doc = {"id": uuid4().hex, "status": "new", "created_at": _now().isoformat(), **doc}
		self._coll.insert_one({"_id": doc["id"], **doc})
		return doc

	def page(self, kind: str | None, status: str | None, offset: int, limit: int) -> tuple[list[dict], int]:
		q = {k: v for k, v in (("kind", kind), ("status", status)) if v}
		rows = list(self._coll.find(q, {"_id": 0}).sort("created_at", -1).skip(offset).limit(limit))
		return rows, self._coll.count_documents(q)

	def set_status(self, mid: str, status: str) -> dict | None:
		self._coll.update_one({"_id": mid}, {"$set": {"status": status}})
		return self._coll.find_one({"_id": mid}, {"_id": 0})

	def counts(self) -> dict[str, int]:
		rows = self._coll.aggregate([{"$match": {"status": "new"}}, {"$group": {"_id": "$kind", "n": {"$sum": 1}}}])
		return {r["_id"]: r["n"] for r in rows}


# --- selection ---

_override: dict | None = None


# --- the landing page's pictures ---


class InMemoryLandingStore:
	"""The list generate() last saved (application/bookd/landing_covers.py): one doc, replaced whole."""

	def __init__(self) -> None:
		self._doc: dict | None = None

	def get(self) -> dict | None:
		return self._doc

	def put(self, doc: dict) -> None:
		self._doc = dict(doc)


class MongoLandingStore:
	_ID = "current"

	def __init__(self) -> None:
		from infrastructure.persistence.bookd import _mongo_db

		s = get_settings()
		self._c = _mongo_db(s.mongo_uri, s.mongo_db)["bookd_landing"]

	def get(self) -> dict | None:
		return self._c.find_one({"_id": self._ID}, {"_id": 0})

	def put(self, doc: dict) -> None:
		self._c.replace_one({"_id": self._ID}, {**doc, "_id": self._ID}, upsert=True)


@lru_cache
def get_landing_store():
	return MongoLandingStore() if get_settings().mongo_uri else InMemoryLandingStore()


def set_ops_stores(*, events=None, messages=None) -> None:
	"""Force stores (tests). Call with no arguments to go back to settings."""
	global _override
	_override = None if events is None and messages is None else {
		"events": events or InMemoryEventStore(), "messages": messages or InMemoryMessageStore(),
	}


@lru_cache
def _events():
	return MongoEventStore() if get_settings().mongo_uri else InMemoryEventStore()


@lru_cache
def _messages():
	return MongoMessageStore() if get_settings().mongo_uri else InMemoryMessageStore()


def get_event_store():
	return _override["events"] if _override else _events()


def get_message_store():
	return _override["messages"] if _override else _messages()
