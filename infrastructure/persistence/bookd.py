import json
import logging
import re
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache

from domain.bookd.chapter_format import pack, unpack
from domain.bookd.readmodels.store import CatalogStore, ProgressStore, ReaderStore, ReviewStore
from domain.bookd.tiers import plan_of, stored_ids
from infrastructure.bookd.chapter_text import ChapterNotFound, ChapterTextStore
from infrastructure.bookd.media import r2_configured
from infrastructure.config import Settings, get_settings

_log = logging.getLogger(__name__)


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


# Fields a book list doesn't need: rows and search carry thousands of books.
_HEAVY = ("chapters", "tracks", "description")


# Set in the admin panel, or by the book's author in the studio (earns, and the price of a book they
# sell); an importer re-running, or the next version being approved, must not undo them. Tags count
# only once an admin has edited them (tags_edited); until then tags_build may replace them.
_ADMIN_FIELDS = ("disabled", "geo", "price", "earns")


def _keep_admin_fields(new: dict, old: dict | None) -> dict:
	if not old:
		return new
	kept = {k: old[k] for k in _ADMIN_FIELDS if k in old and k not in new}
	if old.get("tags_edited"):
		kept |= {"tags": old.get("tags", []), "tags_edited": True}
	return {**new, **kept}


def _card_fields(doc: dict) -> dict:
	# book docs without the per-chapter list, for rows and search
	return {k: v for k, v in doc.items() if k not in _HEAVY}


def _pack(text: list | dict) -> bytes:
	"""Chapter text (chapter_format.pack's shape) is stored zlib-compressed: a few thousand books then
	fit a small cluster."""
	return zlib.compress(json.dumps(text, ensure_ascii=False, separators=(",", ":")).encode(), 9)


def _text_of(chapter: dict) -> list | dict:
	"""A chapter's text and formatting in their stored shape."""
	return pack(chapter["paragraphs"], chapter.get("format"))


def _unpack(doc: dict) -> dict:
	"""A stored chapter with its paragraphs as a list and its format, whether stored packed or (older
	docs) plain."""
	if "z" not in doc:
		return {"format": None, **doc}
	out = {k: v for k, v in doc.items() if k != "z"}
	out.update(unpack(json.loads(zlib.decompress(doc["z"]))))
	return out


# --- in-memory ---


class InMemoryReaderStore:
	def __init__(self) -> None:
		self._docs: dict[str, dict] = {}

	def upsert(self, doc: dict) -> None:
		self._docs[doc["id"]] = dict(doc)

	def get(self, rid: str) -> dict | None:
		d = self._docs.get(rid)
		return dict(d) if d else None

	def get_by_sub(self, sub: str) -> dict | None:
		return next((dict(d) for d in self._docs.values() if d["sub"] == sub), None)

	# --- admin ---

	def count(self) -> int:
		return len(self._docs)

	def tiers(self) -> list[dict]:
		"""[{tier, plan_v, family, n}]: members per stored plan, as stored (see MongoReaderStore.tiers)."""
		out: dict[tuple, int] = {}
		for d in self._docs.values():
			key = (d.get("tier"), d.get("plan_v"), d.get("family"))
			out[key] = out.get(key, 0) + 1
		return [{"tier": t, "plan_v": v, "family": f, "n": n} for (t, v, f), n in out.items()]

	def signups(self, since: str) -> list[dict]:
		"""[{day, n}]: members who joined on each day since `since` (ISO)."""
		out: dict[str, int] = {}
		for d in self._docs.values():
			if d["created_at"] >= since:
				out[d["created_at"][:10]] = out.get(d["created_at"][:10], 0) + 1
		return [{"day": k, "n": v} for k, v in sorted(out.items())]

	def anyone_bought(self, book: str) -> bool:
		"""Whether any member has paid for this book in the Marketplace."""
		return any(book in (d.get("bought") or []) for d in self._docs.values())

	def page(self, offset: int, limit: int) -> list[dict]:
		rows = sorted(self._docs.values(), key=lambda d: d["created_at"], reverse=True)
		return [dict(d) for d in rows[offset : offset + limit]]

	def find_page(
		self, offset: int, limit: int, subs: list[str] | None = None, tier: str | None = None
	) -> tuple[list[dict], int]:
		"""A page of members newest first, and how many match: only `subs`, only on `tier`, when given."""
		want = set(subs) if subs is not None else None
		rows = [
			d for d in self._docs.values()
			if (want is None or d["sub"] in want) and (tier is None or plan_of(d)[0] == tier)
		]
		rows.sort(key=lambda d: d["created_at"], reverse=True)
		return [dict(d) for d in rows[offset : offset + limit]], len(rows)

	# --- plans v2 migration (application.bookd.migrate_plans) ---

	def count_legacy(self, legacy: str) -> int:
		return sum(1 for d in self._docs.values() if d.get("tier") == legacy and "plan_v" not in d)

	def migrate_legacy(self, legacy: str, tier: str, family: bool) -> int:
		n = 0
		for d in self._docs.values():
			if d.get("tier") == legacy and "plan_v" not in d:
				d.update(tier=tier, family=family, plan_v=2)
				n += 1
		return n

	def get_many_by_sub(self, subs: list[str]) -> dict[str, dict]:
		want = set(subs)
		return {d["sub"]: dict(d) for d in self._docs.values() if d["sub"] in want}


class InMemoryCatalogStore:
	def __init__(self) -> None:
		self._books: dict[str, dict] = {}
		self._chapters: dict[tuple[str, int], dict] = {}

	def upsert_book(self, doc: dict) -> None:
		self._books[doc["slug"]] = _keep_admin_fields(dict(doc), self._books.get(doc["slug"]))

	def replace_chapters(self, slug: str, chapters: list[dict]) -> None:
		for key in [k for k in self._chapters if k[0] == slug]:
			del self._chapters[key]
		for c in chapters:
			self._chapters[(slug, c["idx"])] = {"book": slug, **c}

	def set_cover(self, slug: str, url: str) -> None:
		if slug in self._books:
			self._books[slug]["cover_url"] = url

	def set_track_url(self, slug: str, idx: int, url: str) -> None:
		for t in self._books.get(slug, {}).get("tracks", []):
			if t["idx"] == idx:
				t["url"] = url

	def books(self) -> list[dict]:
		return [_card_fields(b) for b in sorted(self._books.values(), key=lambda b: b["title"])]

	def book(self, slug: str) -> dict | None:
		b = self._books.get(slug)
		return dict(b) if b else None

	def chapter(self, slug: str, idx: int) -> dict | None:
		c = self._chapters.get((slug, idx))
		return dict(c) if c else None

	def search(self, q: str, limit: int, languages: list[str] | None = None) -> list[dict]:
		needle = q.lower()
		hits = [
			_card_fields(b)
			for b in self.books()
			if needle in b["title"].lower()
			or needle in b["author"].lower()
			or any(needle in g.lower() for g in b["genres"])
			or any(needle in t.lower() for t in b.get("tags") or [])
			or b.get("language", "en") in (languages or [])
		]
		return hits[:limit]

	def sources(self) -> dict[str, str]:
		return {s: b.get("source", "") for s, b in self._books.items()}

	def storage_bytes(self) -> int:
		return 0

	def update_book(self, slug: str, fields: dict) -> bool:
		if slug not in self._books:
			return False
		self._books[slug].update(fields)
		return True

	def delete_book(self, slug: str) -> None:
		self._books.pop(slug, None)
		for key in [k for k in self._chapters if k[0] == slug]:
			del self._chapters[key]


class InMemoryProgressStore:
	def __init__(self) -> None:
		self._docs: dict[tuple[str, str], dict] = {}

	def put(self, sub: str, book: str, chapter_idx: int, paragraph: int) -> bool:
		"""True when this is the member's first place in the book."""
		new = (sub, book) not in self._docs
		self._docs[(sub, book)] = {
			"sub": sub, "book": book, "chapter_idx": chapter_idx, "paragraph": paragraph, "updated_at": _now(),
		}
		return new

	def get(self, sub: str, book: str) -> dict | None:
		d = self._docs.get((sub, book))
		return dict(d) if d else None

	def recent(self, sub: str, limit: int) -> list[dict]:
		rows = [dict(d) for (s, _), d in self._docs.items() if s == sub]
		rows.sort(key=lambda d: d["updated_at"], reverse=True)
		return rows[:limit]

	def delete_all(self, sub: str) -> None:
		for key in [k for k in self._docs if k[0] == sub]:
			del self._docs[key]


# --- Mongo ---

_NO_ID = {"_id": 0}


@lru_cache
def _mongo_db(uri: str, name: str):
	from pymongo import MongoClient
	from pymongo.server_api import ServerApi

	return MongoClient(uri, server_api=ServerApi("1"))[name]


class MongoReaderStore:
	def __init__(self, settings: Settings) -> None:
		from pymongo import ASCENDING

		self._coll = _mongo_db(settings.mongo_uri, settings.mongo_db)["bookd_readers"]
		self._coll.create_index([("sub", ASCENDING)], unique=True)

	def upsert(self, doc: dict) -> None:
		self._coll.replace_one({"_id": doc["id"]}, {"_id": doc["id"], **doc}, upsert=True)

	def get(self, rid: str) -> dict | None:
		return self._coll.find_one({"_id": rid}, _NO_ID)

	def get_by_sub(self, sub: str) -> dict | None:
		return self._coll.find_one({"sub": sub}, _NO_ID)

	# --- admin ---

	def count(self) -> int:
		return self._coll.count_documents({})

	def tiers(self) -> list[dict]:
		"""[{tier, plan_v, family, n}]: members per stored plan. Grouped by plan_v too, since an id
		without plan_v is from before plans v2 ("gold" was the ₹249 plan): tiers.plan_of tells them apart."""
		rows = self._coll.aggregate([
			{"$group": {"_id": {"tier": "$tier", "plan_v": "$plan_v", "family": "$family"}, "n": {"$sum": 1}}},
		])
		return [{**r["_id"], "n": r["n"]} for r in rows]

	def signups(self, since: str) -> list[dict]:
		rows = self._coll.aggregate([
			{"$match": {"created_at": {"$gte": since}}},
			{"$group": {"_id": {"$substrCP": ["$created_at", 0, 10]}, "n": {"$sum": 1}}},
			{"$sort": {"_id": 1}},
		])
		return [{"day": r["_id"], "n": r["n"]} for r in rows]

	def anyone_bought(self, book: str) -> bool:
		return self._coll.find_one({"bought": book}, {"_id": 1}) is not None

	def page(self, offset: int, limit: int) -> list[dict]:
		return list(self._coll.find({}, _NO_ID).sort("created_at", -1).skip(offset).limit(limit))

	def find_page(
		self, offset: int, limit: int, subs: list[str] | None = None, tier: str | None = None
	) -> tuple[list[dict], int]:
		q: dict = {}
		if subs is not None:
			q["sub"] = {"$in": subs}
		if tier is not None:
			v2, old = stored_ids(tier)
			q["$or"] = [{"plan_v": 2, "tier": {"$in": v2}}, {"plan_v": {"$ne": 2}, "tier": {"$in": old}}]
		rows = self._coll.find(q, _NO_ID).sort("created_at", -1).skip(offset).limit(limit)
		return list(rows), self._coll.count_documents(q)

	# --- plans v2 migration (application.bookd.migrate_plans) ---

	def count_legacy(self, legacy: str) -> int:
		return self._coll.count_documents({"tier": legacy, "plan_v": {"$exists": False}})

	def migrate_legacy(self, legacy: str, tier: str, family: bool, duo: bool = False) -> int:
		"""Rewrite docs still holding a pre-v2 id. The plan_v filter leaves docs written since the deploy
		alone: a v2 "family" is already today's Family."""
		return self._coll.update_many(
			{"tier": legacy, "plan_v": {"$exists": False}},
			{"$set": {"tier": tier, "family": family, "duo": duo, "plan_v": 2}},
		).modified_count

	def get_many_by_sub(self, subs: list[str]) -> dict[str, dict]:
		if not subs:
			return {}
		return {d["sub"]: d for d in self._coll.find({"sub": {"$in": list(set(subs))}}, _NO_ID)}


def _r2_text_store(settings: Settings) -> ChapterTextStore | None:
	return ChapterTextStore() if r2_configured(settings) else None


class MongoCatalogStore:
	"""Books in `bookd_books`; each book doc carries its chapter list (idx, title, words).

	Chapter text lives in R2 when it's configured, at books/<slug>/<idx>.json.gz, and Mongo holds
	nothing per chapter. Without R2, the text goes to `bookd_chapters`, zlib-packed, one doc per
	chapter; `chapters_to_r2` moves it over to R2 later and empties that collection.
	"""

	def __init__(self, settings: Settings, text_store: ChapterTextStore | None = None) -> None:
		from pymongo import ASCENDING

		db = _mongo_db(settings.mongo_uri, settings.mongo_db)
		self._books = db["bookd_books"]
		self._chapters = db["bookd_chapters"]
		self._books.create_index([("title", ASCENDING)])
		self._text = text_store if text_store is not None else _r2_text_store(settings)
		if self._text is None:
			# Only the Mongo fallback needs the collection: creating the index would create it.
			self._chapters.create_index([("book", ASCENDING), ("idx", ASCENDING)], unique=True)

	def upsert_book(self, doc: dict) -> None:
		old = self._books.find_one({"_id": doc["slug"]}, {k: 1 for k in (*_ADMIN_FIELDS, "tags", "tags_edited")})
		doc = _keep_admin_fields(doc, old)
		self._books.replace_one({"_id": doc["slug"]}, {"_id": doc["slug"], **doc}, upsert=True)

	def _listed_idxs(self, slug: str) -> set[int]:
		"""Chapter numbers the stored book doc lists: the ones with text in R2 when R2 is on."""
		doc = self._books.find_one({"_id": slug}, {"chapters.idx": 1})
		return {c["idx"] for c in (doc or {}).get("chapters", [])}

	def replace_chapters(self, slug: str, chapters: list[dict]) -> None:
		if self._text is None:
			self._chapters.delete_many({"book": slug})
			if chapters:
				self._chapters.insert_many([
					{"book": slug, **{k: v for k, v in c.items() if k not in ("paragraphs", "format")}, "z": _pack(_text_of(c))}
					for c in chapters
				])
			return
		# Runs before upsert_book, so the stored doc still lists the previous import's chapters.
		old = self._listed_idxs(slug)
		self._text.put_many(slug, [(c["idx"], _text_of(c)) for c in chapters])
		self._chapters.delete_many({"book": slug})  # text this book may still have in Mongo
		# A shorter re-import leaves R2 objects past the new last chapter.
		self._delete_text(slug, old - {c["idx"] for c in chapters})

	def _delete_text(self, slug: str, idxs: set[int]) -> None:
		if idxs and self._text is not None:
			self._text.delete_many(slug, sorted(idxs))

	def set_cover(self, slug: str, url: str) -> None:
		self._books.update_one({"_id": slug}, {"$set": {"cover_url": url}})

	def set_track_url(self, slug: str, idx: int, url: str) -> None:
		self._books.update_one({"_id": slug, "tracks.idx": idx}, {"$set": {"tracks.$.url": url}})

	def books(self) -> list[dict]:
		"""Every book as a card: no chapter list, narration tracks or description."""
		return list(self._books.find({}, {"_id": 0, **{k: 0 for k in _HEAVY}}).sort("title", 1))

	def book(self, slug: str) -> dict | None:
		return self._books.find_one({"_id": slug}, _NO_ID)

	def chapter(self, slug: str, idx: int) -> dict | None:
		book = self._books.find_one({"_id": slug}, {"_id": 0, "chapters": {"$elemMatch": {"idx": idx}}})
		listed = (book or {}).get("chapters") or []
		if not listed:
			return None
		if self._text is not None:
			try:
				return {"book": slug, **listed[0], **unpack(self._text.get(slug, idx))}
			except ChapterNotFound:
				pass  # not moved to R2 yet: read it from Mongo below
		doc = self._chapters.find_one({"book": slug, "idx": idx}, _NO_ID)
		if doc is None:
			_log.warning("bookd: %s lists chapter %s but no text is stored for it", slug, idx)
			return None
		return _unpack(doc)

	def search(self, q: str, limit: int, languages: list[str] | None = None) -> list[dict]:
		# A few thousand small docs: a case-insensitive scan is fine and needs no text index.
		rx = {"$regex": re.escape(q), "$options": "i"}
		match: list[dict] = [{"title": rx}, {"author": rx}, {"genres": rx}, {"tags": rx}]
		if languages:
			match.append({"language": {"$in": languages}})
		cur = self._books.find({"$or": match}, {"_id": 0, **{k: 0 for k in _HEAVY}})
		return list(cur.sort("title", 1).limit(limit))

	# --- importer bookkeeping ---

	def sources(self) -> dict[str, str]:
		"""{slug: source} for every book stored."""
		return {d["_id"]: d.get("source", "") for d in self._books.find({}, {"source": 1})}

	def storage_bytes(self) -> int:
		"""Data and index bytes across the whole cluster: what a small Atlas tier's quota counts."""
		client = self._books.database.client
		total = 0
		for name in client.list_database_names():
			if name in ("admin", "local", "config"):
				continue
			st = client[name].command("dbStats")
			total += int(st.get("dataSize", 0)) + int(st.get("indexSize", 0))
		return total

	def update_book(self, slug: str, fields: dict) -> bool:
		return self._books.update_one({"_id": slug}, {"$set": fields}).matched_count > 0

	def delete_book(self, slug: str) -> None:
		self._delete_text(slug, self._listed_idxs(slug))
		self._chapters.delete_many({"book": slug})
		self._books.delete_one({"_id": slug})

	# --- moving text from Mongo to R2 (application.bookd.chapters_to_r2) ---

	def books_with_text_in_mongo(self) -> list[str]:
		return sorted(self._chapters.distinct("book", {"r2": {"$ne": True}}))

	def move_text_to_r2(self, slug: str, dry_run: bool = False) -> tuple[int, int, int]:
		"""Upload each of the book's chapters still held in Mongo, then delete its Mongo doc.

		One chapter at a time, so a stopped run carries on where it left off. Docs marked `r2: true`
		(left by an earlier version that kept a title-only doc per chapter) are deleted as they are.
		Returns (moved, already in R2, bytes of text moved).
		"""
		if self._text is None and not dry_run:
			raise RuntimeError("R2 isn't configured")
		docs = list(self._chapters.find({"book": slug}, {"_id": 1, "idx": 1, "r2": 1, "z": 1, "paragraphs": 1}))
		todo = [d for d in docs if not d.get("r2")]
		done = [d["_id"] for d in docs if d.get("r2")]
		size = sum(len(d["z"]) if "z" in d else len(_pack(d.get("paragraphs") or [])) for d in todo)
		if dry_run:
			return len(todo), len(done), size
		if done:
			self._chapters.delete_many({"_id": {"$in": done}})

		def one(d: dict) -> None:
			c = _unpack({k: v for k, v in d.items() if k != "_id"})
			self._text.put(slug, d["idx"], pack(c.get("paragraphs") or [], c.get("format")))
			self._chapters.delete_one({"_id": d["_id"]})

		with ThreadPoolExecutor(max_workers=8) as pool:
			list(pool.map(one, todo))
		return len(todo), len(done), size


class MongoProgressStore:
	def __init__(self, settings: Settings) -> None:
		from pymongo import ASCENDING, DESCENDING

		self._coll = _mongo_db(settings.mongo_uri, settings.mongo_db)["bookd_progress"]
		self._coll.create_index([("sub", ASCENDING), ("book", ASCENDING)], unique=True)
		self._coll.create_index([("sub", ASCENDING), ("updated_at", DESCENDING)])

	def put(self, sub: str, book: str, chapter_idx: int, paragraph: int) -> bool:
		"""True when this is the member's first place in the book (the upsert made the row)."""
		res = self._coll.update_one(
			{"sub": sub, "book": book},
			{"$set": {"chapter_idx": chapter_idx, "paragraph": paragraph, "updated_at": _now()}},
			upsert=True,
		)
		return res.upserted_id is not None

	def get(self, sub: str, book: str) -> dict | None:
		return self._coll.find_one({"sub": sub, "book": book}, _NO_ID)

	def recent(self, sub: str, limit: int) -> list[dict]:
		return list(self._coll.find({"sub": sub}, _NO_ID).sort("updated_at", -1).limit(limit))

	def delete_all(self, sub: str) -> None:
		self._coll.delete_many({"sub": sub})


# --- reviews ---


def _summary(ratings: list[int], with_text: int, tags: dict[str, list[int]] | None = None) -> dict:
	"""Ratings (0-100) in ten bands (0-9, 10-19 ... 90-100), their count and mean, how many
	reviews have text, and each tag's mean from those who rated the tags."""
	histogram = [0] * 10
	for r in ratings:
		histogram[min(9, r // 10)] += 1
	count = len(ratings)
	return {
		"count": count,
		"average": round(sum(ratings) / count, 1) if count else None,
		"histogram": histogram,
		"reviews": with_text,
		"tags": sorted(
			({"tag": t, "average": round(sum(v) / len(v), 1), "count": len(v)} for t, v in (tags or {}).items() if v),
			key=lambda x: (-x["count"], x["tag"]),
		),
	}


class InMemoryReviewStore:
	def __init__(self) -> None:
		self._docs: dict[tuple[str, str], dict] = {}

	def put(self, doc: dict) -> None:
		self._docs[(doc["sub"], doc["book"])] = dict(doc)

	def get(self, sub: str, book: str) -> dict | None:
		d = self._docs.get((sub, book))
		return dict(d) if d else None

	def delete(self, sub: str, book: str) -> bool:
		return self._docs.pop((sub, book), None) is not None

	def _newest(self, docs) -> list[dict]:
		return sorted((dict(d) for d in docs), key=lambda d: d["updated_at"], reverse=True)

	def for_book(self, book: str, offset: int, limit: int, exclude_sub: str | None = None) -> list[dict]:
		docs = [d for (s, b), d in self._docs.items() if b == book and s != exclude_sub and d.get("text") and not d.get("hidden")]
		return self._newest(docs)[offset : offset + limit]

	def summary(self, book: str) -> dict:
		docs = [d for (_, b), d in self._docs.items() if b == book]
		tags: dict[str, list[int]] = {}
		for d in docs:
			for t in d.get("tags") or []:
				tags.setdefault(t["tag"], []).append(t["rating"])
		return _summary(
			[d["rating"] for d in docs if d.get("rating") is not None],
			sum(1 for d in docs if d.get("text") and not d.get("hidden")),
			tags,
		)

	def averages(self) -> dict[str, tuple[float, int]]:
		"""{book: (mean rating 0-100, how many rated it)} for every rated book, for lists of books."""
		ratings: dict[str, list[int]] = {}
		for (_, b), d in self._docs.items():
			if d.get("rating") is not None:
				ratings.setdefault(b, []).append(d["rating"])
		return {b: (round(sum(r) / len(r), 1), len(r)) for b, r in ratings.items()}

	def by_sub(self, sub: str, offset: int, limit: int) -> list[dict]:
		return self._newest(d for (s, _), d in self._docs.items() if s == sub)[offset : offset + limit]

	def count_by_sub(self, sub: str) -> int:
		return sum(1 for (s, _) in self._docs if s == sub)

	def total(self) -> int:
		return len(self._docs)

	def set_reviewer(self, sub: str, reviewer: dict) -> None:
		for (s, _), d in self._docs.items():
			if s == sub:
				d["reviewer"] = dict(reviewer)

	def set_hidden(self, sub: str, hidden: bool) -> None:
		for (s, _), d in self._docs.items():
			if s == sub:
				d["hidden"] = hidden

	def delete_all(self, sub: str) -> None:
		for key in [k for k in self._docs if k[0] == sub]:
			del self._docs[key]


class MongoReviewStore:
	"""`bookd_reviews`, one doc per (sub, book). Ratings are summed per book on read: a book has
	a few hundred reviews at most, and the (book, rating) index covers the count."""

	def __init__(self, settings: Settings) -> None:
		from pymongo import ASCENDING, DESCENDING

		self._coll = _mongo_db(settings.mongo_uri, settings.mongo_db)["bookd_reviews"]
		self._coll.create_index([("sub", ASCENDING), ("book", ASCENDING)], unique=True)
		self._coll.create_index([("sub", ASCENDING), ("updated_at", DESCENDING)])
		self._coll.create_index([("book", ASCENDING), ("updated_at", DESCENDING)])
		self._coll.create_index([("book", ASCENDING), ("rating", ASCENDING)])

	def put(self, doc: dict) -> None:
		self._coll.replace_one({"sub": doc["sub"], "book": doc["book"]}, dict(doc), upsert=True)

	def get(self, sub: str, book: str) -> dict | None:
		return self._coll.find_one({"sub": sub, "book": book}, _NO_ID)

	def delete(self, sub: str, book: str) -> bool:
		return self._coll.delete_one({"sub": sub, "book": book}).deleted_count > 0

	def for_book(self, book: str, offset: int, limit: int, exclude_sub: str | None = None) -> list[dict]:
		q: dict = {"book": book, "text": {"$gt": ""}, "hidden": {"$ne": True}}
		if exclude_sub:
			q["sub"] = {"$ne": exclude_sub}
		return list(self._coll.find(q, _NO_ID).sort("updated_at", -1).skip(offset).limit(limit))

	def summary(self, book: str) -> dict:
		ratings: list[int] = []
		for row in self._coll.aggregate([
			{"$match": {"book": book, "rating": {"$gte": 0}}},
			{"$group": {"_id": "$rating", "n": {"$sum": 1}}},
		]):
			ratings += [int(row["_id"])] * int(row["n"])
		tags: dict[str, list[int]] = {}
		for row in self._coll.aggregate([
			{"$match": {"book": book, "tags.0": {"$exists": True}}},
			{"$unwind": "$tags"},
			{"$group": {"_id": {"tag": "$tags.tag", "r": "$tags.rating"}, "n": {"$sum": 1}}},
		]):
			tags.setdefault(row["_id"]["tag"], []).extend([int(row["_id"]["r"])] * int(row["n"]))
		with_text = self._coll.count_documents({"book": book, "text": {"$gt": ""}, "hidden": {"$ne": True}})
		return _summary(ratings, with_text, tags)

	def averages(self) -> dict[str, tuple[float, int]]:
		"""{book: (mean rating 0-100, how many rated it)} for every rated book, for lists of books."""
		rows = self._coll.aggregate([
			{"$match": {"rating": {"$gte": 0}}},
			{"$group": {"_id": "$book", "sum": {"$sum": "$rating"}, "n": {"$sum": 1}}},
		])
		return {r["_id"]: (round(r["sum"] / r["n"], 1), int(r["n"])) for r in rows}

	def by_sub(self, sub: str, offset: int, limit: int) -> list[dict]:
		return list(self._coll.find({"sub": sub}, _NO_ID).sort("updated_at", -1).skip(offset).limit(limit))

	def count_by_sub(self, sub: str) -> int:
		return self._coll.count_documents({"sub": sub})

	def total(self) -> int:
		return self._coll.estimated_document_count()

	def set_reviewer(self, sub: str, reviewer: dict) -> None:
		self._coll.update_many({"sub": sub, "reviewer": {"$ne": reviewer}}, {"$set": {"reviewer": reviewer}})

	def set_hidden(self, sub: str, hidden: bool) -> None:
		"""Deactivation hides the member's reviews from book pages; ratings still count."""
		self._coll.update_many({"sub": sub}, {"$set": {"hidden": hidden}})

	def delete_all(self, sub: str) -> None:
		self._coll.delete_many({"sub": sub})


# --- payments ---


class PaymentStore:
	"""`bookd_payments`: each Razorpay order that granted a plan, keyed by order id, and each
	subscription charge, keyed by payment id. confirm() records an order before it grants anything,
	so the same payment proof can't extend a plan twice. Subscription charges are a record only:
	their renews_at comes from Razorpay, so applying one twice changes nothing. So are Marketplace
	orders (kind "books"): bookd_market keeps what was in them."""

	def __init__(self) -> None:
		# The social collection layer, used as is: it runs the same on Mongo and in memory. This
		# store isn't registered in bookd_social's _CLASSES.
		from infrastructure.persistence.bookd_social import ASC, _coll

		self._c = _coll("bookd_payments", [([("sub", ASC), ("created_at", ASC)], {})])

	def record(self, order_id: str, sub: str, payment_id: str, grant: dict) -> bool:
		"""True when the order is new. False when it was recorded already: nothing changes."""
		doc = {"id": order_id, "sub": sub, "payment_id": payment_id, **grant, "created_at": _now()}
		try:
			self._c.insert(doc)
		except KeyError:  # in memory
			return False
		except Exception as exc:
			from pymongo.errors import DuplicateKeyError

			if isinstance(exc, DuplicateKeyError):
				return False
			raise
		return True

	def get(self, order_id: str) -> dict | None:
		return self._c.get(order_id)

	def forget(self, order_id: str) -> None:
		"""Undo record() when granting the plan failed, so the member can verify again."""
		self._c.delete_many({"id": order_id})


@lru_cache
def get_payment_store() -> PaymentStore:
	return PaymentStore()


class RazorpayPlanStore:
	"""`bookd_razorpay_plans`: the Razorpay Plan made for each (key id, tier, term, price), so
	subscriptions reuse one. A new price, or switching between test and live keys, makes a new one."""

	def __init__(self) -> None:
		from infrastructure.persistence.bookd_social import _coll

		self._c = _coll("bookd_razorpay_plans", [])

	@staticmethod
	def key(key_id: str, tier: str, term: str, amount: int, currency: str) -> str:
		return f"{key_id}|{tier}|{term}|{amount}|{currency}"

	def get(self, key: str) -> str | None:
		return (self._c.get(key) or {}).get("plan_id")

	def put(self, key: str, plan_id: str) -> str:
		"""Keeps the first plan id stored for `key` and returns it: two requests racing make two
		Razorpay plans, and both subscribe to the same one from then on."""
		if self._c.insert_new({"id": key, "plan_id": plan_id, "created_at": _now()}):
			return plan_id
		return self.get(key) or plan_id


@lru_cache
def get_razorpay_plan_store() -> RazorpayPlanStore:
	return RazorpayPlanStore()


# --- selection ---

_override: dict | None = None


def set_stores(*, readers=None, catalog=None, progress=None, reviews=None) -> None:
	"""Force stores (tests). Call with no arguments to go back to settings."""
	global _override
	if readers is None and catalog is None and progress is None and reviews is None:
		_override = None
	else:
		_override = {
			"readers": readers, "catalog": catalog, "progress": progress,
			"reviews": reviews if reviews is not None else InMemoryReviewStore(),
		}


def mongo_configured() -> bool:
	return bool(get_settings().mongo_uri)


@lru_cache
def _readers() -> ReaderStore:
	s = get_settings()
	return MongoReaderStore(s) if s.mongo_uri else InMemoryReaderStore()


@lru_cache
def _catalog() -> CatalogStore:
	s = get_settings()
	return MongoCatalogStore(s) if s.mongo_uri else InMemoryCatalogStore()


@lru_cache
def _progress() -> ProgressStore:
	s = get_settings()
	return MongoProgressStore(s) if s.mongo_uri else InMemoryProgressStore()


@lru_cache
def _reviews() -> ReviewStore:
	s = get_settings()
	return MongoReviewStore(s) if s.mongo_uri else InMemoryReviewStore()


def get_reader_store() -> ReaderStore:
	return _override["readers"] if _override else _readers()


def get_catalog_store() -> CatalogStore:
	return _override["catalog"] if _override else _catalog()


def get_progress_store() -> ProgressStore:
	return _override["progress"] if _override else _progress()


def get_review_store() -> ReviewStore:
	return _override["reviews"] if _override else _reviews()
