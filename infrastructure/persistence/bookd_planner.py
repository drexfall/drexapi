"""An author's planning for the books they write: goals, the outline, a notebook of characters,
places and notes, earlier versions of chapters, and how many words they wrote each day. In memory
without MONGODB_URI, Mongo with it, on bookd_social's collection layer.

All of it is the author's own. It sits apart from the manuscript (bookd_studio) so nothing that
returns a manuscript, to the admins who review it or to readers, can carry it along.

  bookd_studio_plans      {id: "<manuscript>", manuscript, words, due}: the book's goal
                          {id: "<manuscript>:<chapter>", manuscript, chapter, synopsis, stage, notes}
                          {id: "author:<sub>", owner, daily}: words the author means to write a day
  bookd_story_notes       {id: "<manuscript>:<note>", note, manuscript, kind (character / place /
                           note), name, about, text, created_at, updated_at}
  bookd_chapter_versions  {id, manuscript, chapter, kind (auto / named / deleted), label, title, at,
                           words, z: the text as bookd_studio packs it, plan: a deleted
                           chapter's synopsis, stage and notes}
  bookd_writing_days      {id: "<manuscript>|<day>", owner, manuscript, day, added, removed, start,
                           words}: words typed and cut that day, and the book's length before and after
"""

from functools import lru_cache
from uuid import uuid4

from infrastructure.persistence.bookd_social import ASC, DESC, _coll, _MemColl
from infrastructure.persistence.bookd_studio import _pack, _unpack


class PlannerStore:
	def __init__(self, coll=_coll) -> None:
		self._plans = coll("bookd_studio_plans", [([("manuscript", ASC)], {})])
		self._notes = coll("bookd_story_notes", [([("manuscript", ASC), ("created_at", ASC)], {})])
		self._versions = coll("bookd_chapter_versions", [([("manuscript", ASC), ("chapter", ASC), ("at", DESC)], {})])
		self._days = coll("bookd_writing_days", [
			([("owner", ASC), ("day", ASC)], {}),
			([("manuscript", ASC), ("day", ASC)], {}),
		])

	# --- goals and the outline ---

	def goal(self, mid: str) -> dict:
		doc = self._plans.get(mid) or {}
		return {"words": doc.get("words"), "due": doc.get("due")}

	def set_goal(self, mid: str, words: int | None, due: str | None) -> None:
		self._plans.upsert({"id": mid, "manuscript": mid, "words": words, "due": due})

	def daily(self, sub: str) -> int | None:
		return (self._plans.get(f"author:{sub}") or {}).get("daily")

	def set_daily(self, sub: str, words: int | None) -> None:
		self._plans.upsert({"id": f"author:{sub}", "owner": sub, "daily": words})

	def chapters(self, mid: str) -> dict[str, dict]:
		"""{chapter id: {synopsis, stage, notes}} for the chapters that have a plan."""
		return {d["chapter"]: d for d in self._plans.find({"manuscript": mid}) if d.get("chapter")}

	def set_chapter(self, mid: str, cid: str, fields: dict) -> dict:
		pid = f"{mid}:{cid}"
		self._plans.insert_new({"id": pid, "manuscript": mid, "chapter": cid, "synopsis": "", "stage": None, "notes": ""})
		self._plans.update_one({"id": pid}, fields)
		return self._plans.get(pid) or {}

	# --- the notebook ---

	def notes(self, mid: str) -> list[dict]:
		return self._notes.find({"manuscript": mid}, [("created_at", ASC)])

	def note(self, mid: str, nid: str) -> dict | None:
		return self._notes.get(f"{mid}:{nid}")

	def count_notes(self, mid: str) -> int:
		return self._notes.count({"manuscript": mid})

	def put_note(self, mid: str, nid: str, doc: dict) -> None:
		self._notes.upsert({**doc, "id": f"{mid}:{nid}", "note": nid, "manuscript": mid})

	def delete_note(self, mid: str, nid: str) -> None:
		self._notes.delete_many({"id": f"{mid}:{nid}"})

	# --- versions ---

	def add_version(
		self, mid: str, cid: str, *, kind: str, label: str, title: str, at: str, words: int, text: dict, **extra
	) -> dict:
		doc = {
			"id": uuid4().hex, "manuscript": mid, "chapter": cid, "kind": kind, "label": label, "title": title,
			"at": at, "words": words, "z": _pack(text["paragraphs"], text["format"]), **extra,
		}
		self._versions.insert(doc)
		return doc

	def versions(self, mid: str, cid: str | None = None, kinds: list[str] | None = None) -> list[dict]:
		"""Newest first."""
		q: dict = {"manuscript": mid}
		if cid is not None:
			q["chapter"] = cid
		if kinds is not None:
			q["kind"] = {"$in": kinds}
		return self._versions.find(q, [("at", DESC)])

	def latest_version(self, mid: str, cid: str) -> dict | None:
		rows = self._versions.find({"manuscript": mid, "chapter": cid}, [("at", DESC)], 0, 1)
		return rows[0] if rows else None

	def version(self, vid: str) -> dict | None:
		return self._versions.get(vid)

	@staticmethod
	def version_text(doc: dict) -> dict:
		return _unpack(doc["z"])

	def delete_versions(self, ids: list[str]) -> None:
		if ids:
			self._versions.delete_many({"id": {"$in": ids}})

	def delete_chapter(self, mid: str, cid: str) -> None:
		"""A chapter's plan and versions. Its `deleted` version, which brings it back, stays."""
		self._plans.delete_many({"id": f"{mid}:{cid}"})
		self._versions.delete_many({"manuscript": mid, "chapter": cid, "kind": {"$ne": "deleted"}})

	# --- writing days ---

	def wrote(self, owner: str, mid: str, day: str, added: int, removed: int, before: int, after: int) -> None:
		"""`before` and `after`: the book's length around this change."""
		did = f"{mid}|{day}"
		self._days.insert_new({
			"id": did, "owner": owner, "manuscript": mid, "day": day, "added": 0, "removed": 0, "start": before, "words": after,
		})
		if added:
			self._days.inc(did, "added", added)
		if removed:
			self._days.inc(did, "removed", removed)
		self._days.update_one({"id": did}, {"words": after})

	def days(self, owner: str, mid: str | None = None) -> list[dict]:
		"""Oldest first."""
		q = {"owner": owner} if mid is None else {"manuscript": mid}
		return self._days.find(q, [("day", ASC)])

	# --- deletion ---

	def delete_book(self, mid: str) -> None:
		for c in (self._plans, self._notes, self._versions, self._days):
			c.delete_many({"manuscript": mid})

	def delete_author(self, sub: str) -> None:
		self._plans.delete_many({"id": f"author:{sub}"})
		self._days.delete_many({"owner": sub})


_override: PlannerStore | None = None


def use_memory_planner_store(on: bool = True) -> None:
	"""Force a fresh in-memory store (tests). Call with False to go back to settings."""
	global _override
	_override = PlannerStore(lambda _name, _indexes: _MemColl()) if on else None


@lru_cache
def _store() -> PlannerStore:
	return PlannerStore()


def get_planner_store() -> PlannerStore:
	return _override if _override is not None else _store()
