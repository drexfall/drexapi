import re
from datetime import datetime, timezone
from functools import lru_cache

from domain.bookd.readmodels.store import CatalogStore, ProgressStore, ReaderStore
from infrastructure.config import Settings, get_settings


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


def _card_fields(doc: dict) -> dict:
	# book docs without the per-chapter list, for rows and search
	return {k: v for k, v in doc.items() if k != "chapters"}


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


class InMemoryCatalogStore:
	def __init__(self) -> None:
		self._books: dict[str, dict] = {}
		self._chapters: dict[tuple[str, int], dict] = {}

	def upsert_book(self, doc: dict) -> None:
		self._books[doc["slug"]] = dict(doc)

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
		return [dict(b) for b in sorted(self._books.values(), key=lambda b: b["title"])]

	def book(self, slug: str) -> dict | None:
		b = self._books.get(slug)
		return dict(b) if b else None

	def chapter(self, slug: str, idx: int) -> dict | None:
		c = self._chapters.get((slug, idx))
		return dict(c) if c else None

	def search(self, q: str, limit: int) -> list[dict]:
		needle = q.lower()
		hits = [
			_card_fields(b)
			for b in self.books()
			if needle in b["title"].lower()
			or needle in b["author"].lower()
			or any(needle in g.lower() for g in b["genres"])
		]
		return hits[:limit]


class InMemoryProgressStore:
	def __init__(self) -> None:
		self._docs: dict[tuple[str, str], dict] = {}

	def put(self, sub: str, book: str, chapter_idx: int, paragraph: int) -> None:
		self._docs[(sub, book)] = {
			"sub": sub, "book": book, "chapter_idx": chapter_idx, "paragraph": paragraph, "updated_at": _now(),
		}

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


class MongoCatalogStore:
	def __init__(self, settings: Settings) -> None:
		from pymongo import ASCENDING

		db = _mongo_db(settings.mongo_uri, settings.mongo_db)
		self._books = db["bookd_books"]
		self._chapters = db["bookd_chapters"]
		self._books.create_index([("title", ASCENDING)])
		self._chapters.create_index([("book", ASCENDING), ("idx", ASCENDING)], unique=True)

	def upsert_book(self, doc: dict) -> None:
		self._books.replace_one({"_id": doc["slug"]}, {"_id": doc["slug"], **doc}, upsert=True)

	def replace_chapters(self, slug: str, chapters: list[dict]) -> None:
		self._chapters.delete_many({"book": slug})
		if chapters:
			self._chapters.insert_many([{"book": slug, **c} for c in chapters])

	def set_cover(self, slug: str, url: str) -> None:
		self._books.update_one({"_id": slug}, {"$set": {"cover_url": url}})

	def set_track_url(self, slug: str, idx: int, url: str) -> None:
		self._books.update_one({"_id": slug, "tracks.idx": idx}, {"$set": {"tracks.$.url": url}})

	def books(self) -> list[dict]:
		return list(self._books.find({}, _NO_ID).sort("title", 1))

	def book(self, slug: str) -> dict | None:
		return self._books.find_one({"_id": slug}, _NO_ID)

	def chapter(self, slug: str, idx: int) -> dict | None:
		return self._chapters.find_one({"book": slug, "idx": idx}, _NO_ID)

	def search(self, q: str, limit: int) -> list[dict]:
		# A few dozen books: a case-insensitive scan is fine and needs no text index.
		rx = {"$regex": re.escape(q), "$options": "i"}
		cur = self._books.find(
			{"$or": [{"title": rx}, {"author": rx}, {"genres": rx}]},
			{"_id": 0, "chapters": 0},
		)
		return list(cur.sort("title", 1).limit(limit))


class MongoProgressStore:
	def __init__(self, settings: Settings) -> None:
		from pymongo import ASCENDING, DESCENDING

		self._coll = _mongo_db(settings.mongo_uri, settings.mongo_db)["bookd_progress"]
		self._coll.create_index([("sub", ASCENDING), ("book", ASCENDING)], unique=True)
		self._coll.create_index([("sub", ASCENDING), ("updated_at", DESCENDING)])

	def put(self, sub: str, book: str, chapter_idx: int, paragraph: int) -> None:
		self._coll.update_one(
			{"sub": sub, "book": book},
			{"$set": {"chapter_idx": chapter_idx, "paragraph": paragraph, "updated_at": _now()}},
			upsert=True,
		)

	def get(self, sub: str, book: str) -> dict | None:
		return self._coll.find_one({"sub": sub, "book": book}, _NO_ID)

	def recent(self, sub: str, limit: int) -> list[dict]:
		return list(self._coll.find({"sub": sub}, _NO_ID).sort("updated_at", -1).limit(limit))

	def delete_all(self, sub: str) -> None:
		self._coll.delete_many({"sub": sub})


# --- newsletter ---


class InMemoryNewsletterStore:
	def __init__(self) -> None:
		self._docs: dict[str, dict] = {}

	def subscribe(self, email: str, source: str) -> None:
		self._docs.setdefault(email, {"email": email, "source": source, "created_at": _now()})


class MongoNewsletterStore:
	"""One document per address, keyed by it: subscribing twice changes nothing."""

	def __init__(self, settings: Settings) -> None:
		self._coll = _mongo_db(settings.mongo_uri, settings.mongo_db)["bookd_newsletter"]

	def subscribe(self, email: str, source: str) -> None:
		self._coll.update_one(
			{"_id": email},
			{"$setOnInsert": {"email": email, "source": source, "created_at": _now()}},
			upsert=True,
		)


@lru_cache
def get_newsletter_store() -> InMemoryNewsletterStore | MongoNewsletterStore:
	s = get_settings()
	return MongoNewsletterStore(s) if s.mongo_uri else InMemoryNewsletterStore()


# --- selection ---

_override: dict | None = None


def set_stores(*, readers=None, catalog=None, progress=None) -> None:
	"""Force stores (tests). Call with no arguments to go back to settings."""
	global _override
	if readers is None and catalog is None and progress is None:
		_override = None
	else:
		_override = {"readers": readers, "catalog": catalog, "progress": progress}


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


def get_reader_store() -> ReaderStore:
	return _override["readers"] if _override else _readers()


def get_catalog_store() -> CatalogStore:
	return _override["catalog"] if _override else _catalog()


def get_progress_store() -> ProgressStore:
	return _override["progress"] if _override else _progress()
