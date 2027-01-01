"""The author studio's data: manuscripts (an author's books while they write and edit them), their
chapter text, and cover images and pictures (illustrations, page backgrounds) when ImageKit isn't
configured. In memory without MONGODB_URI, Mongo
with it, on bookd_social's collection layer.

A manuscript is not the catalog book. The catalog book (bookd_books, chapter text in R2) is made
from it when an admin approves it, and stays as it was while the author edits the next version.

  bookd_manuscripts       {id, owner (sub), title, description, language, genres, tags, year,
                           cover_url, status, slug, live, review_note, chapters: [{id, title, words,
                           updated_at}], words, created_at, updated_at, submitted_at, reviewed_at,
                           published_at, changed_since_publish, paper (domain.bookd.paper),
                           look (domain.bookd.look),
                           images: {url: [width, height]} for every picture uploaded to it}
  bookd_manuscript_text   {id: "<manuscript>:<chapter>", manuscript, z: zlib JSON paragraphs, or
                           {p: paragraphs, f: format} when formatted (domain.bookd.chapter_format)}
  bookd_studio_covers     {id, manuscript, content_type, data}
  bookd_studio_images     {id, manuscript, content_type, data}
"""

import json
import zlib
from functools import lru_cache

from domain.bookd.chapter_format import pack, unpack
from infrastructure.persistence.bookd_social import ASC, DESC, _coll, _MemColl


def _pack(paragraphs: list[str], format: list | None) -> bytes:
	return zlib.compress(json.dumps(pack(paragraphs, format), ensure_ascii=False, separators=(",", ":")).encode(), 6)


def _unpack(z: bytes) -> dict:
	return unpack(json.loads(zlib.decompress(z)))


class ManuscriptStore:
	def __init__(self) -> None:
		self._m = _coll("bookd_manuscripts", [
			([("owner", ASC), ("updated_at", DESC)], {}),
			([("status", ASC), ("submitted_at", ASC)], {}),
		])
		self._t = _coll("bookd_manuscript_text", [([("manuscript", ASC)], {})])
		self._covers = _coll("bookd_studio_covers", [([("manuscript", ASC)], {})])
		self._images = _coll("bookd_studio_images", [([("manuscript", ASC)], {})])

	# --- manuscripts ---

	def add(self, doc: dict) -> None:
		self._m.insert(doc)

	def get(self, mid: str) -> dict | None:
		return self._m.get(mid)

	def save(self, doc: dict) -> None:
		self._m.upsert(doc)

	def by_owner(self, owner: str) -> list[dict]:
		return self._m.find({"owner": owner}, [("updated_at", DESC)])

	def count_by_owner(self, owner: str) -> int:
		return self._m.count({"owner": owner})

	def by_status(self, status: str | None, offset: int, limit: int) -> list[dict]:
		q = {"status": status} if status else {}
		# The review queue is first come, first served.
		return self._m.find(q, [("submitted_at", ASC)] if status == "in_review" else [("updated_at", DESC)], offset, limit)

	def count_status(self, status: str | None) -> int:
		return self._m.count({"status": status} if status else {})

	def delete(self, mid: str, pictures: bool = True) -> None:
		"""`pictures`: False leaves its cover and pictures, for the published copy some readers keep."""
		self._t.delete_many({"manuscript": mid})
		if pictures:
			self._covers.delete_many({"manuscript": mid})
			self._images.delete_many({"manuscript": mid})
		self._m.delete_many({"id": mid})

	# --- chapter text ---

	def put_text(self, mid: str, cid: str, paragraphs: list[str], format: list | None = None) -> None:
		self._t.upsert({"id": f"{mid}:{cid}", "manuscript": mid, "z": _pack(paragraphs, format)})

	def get_text(self, mid: str, cid: str) -> dict:
		"""{"paragraphs": [...], "format": [...] or None}; empty for a chapter with no text stored."""
		doc = self._t.get(f"{mid}:{cid}")
		return _unpack(doc["z"]) if doc else unpack(None)

	def delete_text(self, mid: str, cid: str) -> None:
		self._t.delete_many({"id": f"{mid}:{cid}"})

	# --- covers (only when ImageKit isn't configured) ---

	def put_cover(self, cover_id: str, mid: str, content_type: str, data: bytes) -> None:
		# One cover per manuscript: the old one goes when a new one comes.
		self._covers.delete_many({"manuscript": mid})
		self._covers.upsert({"id": cover_id, "manuscript": mid, "content_type": content_type, "data": data})

	def get_cover(self, cover_id: str) -> dict | None:
		return self._covers.get(cover_id)

	def delete_covers(self, mid: str) -> None:
		self._covers.delete_many({"manuscript": mid})

	# --- pictures in the book (only when ImageKit isn't configured) ---

	def put_image(self, image_id: str, mid: str, content_type: str, data: bytes) -> None:
		self._images.upsert({"id": image_id, "manuscript": mid, "content_type": content_type, "data": data})

	def get_image(self, image_id: str) -> dict | None:
		return self._images.get(image_id)

	# --- members' own pictures, kept with the book pictures (only when ImageKit isn't configured) ---

	def put_avatar(self, image_id: str, owner: str, content_type: str, data: bytes) -> None:
		# One picture per member: the old one goes when a new one comes.
		self.delete_avatars(owner)
		self._images.upsert({"id": image_id, "manuscript": f"avatar:{owner}", "content_type": content_type, "data": data})

	def delete_avatars(self, owner: str) -> None:
		self._images.delete_many({"manuscript": f"avatar:{owner}"})


_override: ManuscriptStore | None = None


def use_memory_studio_store(on: bool = True) -> None:
	"""Force a fresh in-memory store (tests). Call with False to go back to settings."""
	global _override
	if not on:
		_override = None
		return
	store = ManuscriptStore.__new__(ManuscriptStore)
	store._m, store._t, store._covers, store._images = _MemColl(), _MemColl(), _MemColl(), _MemColl()
	_override = store


@lru_cache
def _store() -> ManuscriptStore:
	return ManuscriptStore()


def get_manuscript_store() -> ManuscriptStore:
	return _override if _override is not None else _store()
