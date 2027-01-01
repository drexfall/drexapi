"""The studio's writing tools beside the text itself: a goal for the book and one for the day, the
outline (a synopsis, a stage and notes for each chapter), a notebook of characters, places and
notes, earlier versions of a chapter, chapters deleted by mistake, and the words written each day.

- All of it belongs to the author. Admins reviewing the book and readers never get any of it, so
  none of it goes through studio.view or studio.admin_get. It never counts as a change to the book,
  and works while the book is in review; only bringing old text back needs the book to be editable.
- Versions: the text as it was is kept before a save replaces it, at most once every VERSION_EVERY
  and VERSIONS_AUTO_MAX per chapter (the oldest go first). Versions the author names stay.
- A deleted chapter can come back for DELETED_DAYS.
- Words are counted as they're typed: a save that makes the chapter longer adds the difference to
  the day, one that makes it shorter counts it as cut. Imported chapters change the book's length
  and count as neither. The app says which day it is where the author is.
"""

import re
from datetime import date, datetime, timedelta, timezone

from application.bookd import studio
from application.bookd.studio import StudioConflict, StudioInvalid, StudioNotFound
from infrastructure.persistence.bookd_planner import get_planner_store
from infrastructure.persistence.bookd_studio import get_manuscript_store

STAGES = ("todo", "draft", "revise", "done")
NOTE_KINDS = ("character", "place", "note")
SYNOPSIS_MAX = 2000
CHAPTER_NOTES_MAX = 20_000
NOTE_NAME_MAX = 120
NOTE_ABOUT_MAX = 300
NOTE_TEXT_MAX = 20_000
NOTES_MAX = 500
LABEL_MAX = 120
DAILY_MAX = 50_000
VERSION_EVERY = timedelta(minutes=15)
VERSIONS_AUTO_MAX = 30
VERSIONS_NAMED_MAX = 30
DELETED_DAYS = 30
# How far back an edit made offline may be dated.
DAY_BACK = 31
_NOTE_ID = re.compile(r"^[a-f0-9]{8,32}$")


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


def _long(value: str | None, what: str, limit: int) -> str:
	"""Text the author typed in paragraphs: line breaks stay."""
	t = str(value or "").replace("\r", "").strip()
	if len(t) > limit:
		raise StudioInvalid(f"The {what} is over {limit:,} characters.")
	return t


def _short(value: str | None, what: str, limit: int) -> str:
	t = " ".join(str(value or "").split())
	if len(t) > limit:
		raise StudioInvalid(f"The {what} is over {limit:,} characters.")
	return t


def _date(value: str | None, what: str) -> str | None:
	if not value:
		return None
	try:
		return date.fromisoformat(value).isoformat()
	except ValueError as exc:
		raise StudioInvalid(f"The {what} isn't a date.") from exc


def writing_day(day: str | None) -> str:
	"""The author's own calendar day, as their app gives it; today in UTC when it doesn't, or gives one
	that can't be right."""
	today = datetime.now(timezone.utc).date()
	try:
		d = date.fromisoformat(day or "")
	except ValueError:
		return today.isoformat()
	return d.isoformat() if today - timedelta(days=DAY_BACK) <= d <= today + timedelta(days=1) else today.isoformat()


# --- goals and the outline ---


def _chapter_plan(d: dict | None) -> dict:
	d = d or {}
	return {"synopsis": d.get("synopsis") or "", "stage": d.get("stage"), "notes": d.get("notes") or ""}


def plan(sub: str, mid: str) -> dict:
	doc = studio._mine(sub, mid)
	store = get_planner_store()
	plans = store.chapters(mid)
	return {
		"goal": store.goal(mid),
		"chapters": [{"id": c["id"], **_chapter_plan(plans.get(c["id"]))} for c in doc["chapters"]],
		"notes": [_note(n) for n in store.notes(mid)],
		"deleted": deleted(mid),
	}


def set_goal(sub: str, mid: str, words: int | None, due: str | None) -> dict:
	studio._mine(sub, mid)
	if words is not None and not 1 <= words <= studio.BOOK_WORDS_MAX:
		raise StudioInvalid(f"A goal is a number of words from 1 to {studio.BOOK_WORDS_MAX:,}.")
	get_planner_store().set_goal(mid, words, _date(due, "goal's date"))
	return plan(sub, mid)


def set_chapter(sub: str, mid: str, cid: str, fields: dict) -> dict:
	"""Only the fields given change: synopsis, stage (None to go by the words in it), notes."""
	doc = studio._mine(sub, mid)
	studio._chapter_index(doc, cid)
	out: dict = {}
	if "synopsis" in fields:
		out["synopsis"] = _long(fields["synopsis"], "synopsis", SYNOPSIS_MAX)
	if "notes" in fields:
		out["notes"] = _long(fields["notes"], "notes", CHAPTER_NOTES_MAX)
	if "stage" in fields:
		if fields["stage"] is not None and fields["stage"] not in STAGES:
			raise StudioInvalid("That isn't a stage bookd knows.")
		out["stage"] = fields["stage"]
	return {"id": cid, **_chapter_plan(get_planner_store().set_chapter(mid, cid, out))}


# --- the notebook ---


def _note(d: dict) -> dict:
	return {
		"id": d["note"], "kind": d["kind"], "name": d["name"], "about": d.get("about") or "", "text": d.get("text") or "",
		"created_at": d["created_at"], "updated_at": d["updated_at"],
	}


def put_note(sub: str, mid: str, nid: str, kind: str, name: str, about: str, text: str) -> dict:
	"""Make or replace a note. The app makes the id, so a note written offline and sent twice is one."""
	studio._mine(sub, mid)
	if not _NOTE_ID.match(nid):
		raise StudioInvalid("That note's id isn't one bookd makes.")
	if kind not in NOTE_KINDS:
		raise StudioInvalid("A note is about a character or a place, or is just a note.")
	store = get_planner_store()
	old = store.note(mid, nid)
	if old is None and store.count_notes(mid) >= NOTES_MAX:
		raise StudioConflict("limit", f"A book's notebook holds up to {NOTES_MAX} notes.")
	now = _now()
	store.put_note(mid, nid, {
		"kind": kind,
		"name": _short(name, "name", NOTE_NAME_MAX),
		"about": _short(about, "line about them", NOTE_ABOUT_MAX),
		"text": _long(text, "note", NOTE_TEXT_MAX),
		"created_at": old["created_at"] if old else now,
		"updated_at": now,
	})
	return _note(store.note(mid, nid) or {})


def delete_note(sub: str, mid: str, nid: str) -> None:
	studio._mine(sub, mid)
	get_planner_store().delete_note(mid, nid)


# --- versions ---


def _version(d: dict) -> dict:
	return {"id": d["id"], "at": d["at"], "words": d["words"], "title": d["title"], "label": d["label"] or None, "named": d["kind"] == "named"}


def _their_version(doc: dict, cid: str, vid: str) -> dict:
	v = get_planner_store().version(vid)
	if not v or v["manuscript"] != doc["id"] or v["chapter"] != cid or v["kind"] == "deleted":
		raise StudioNotFound("That version isn't here any more.")
	return v


def versions(sub: str, mid: str, cid: str) -> list[dict]:
	doc = studio._mine(sub, mid)
	studio._chapter_index(doc, cid)
	return [_version(v) for v in get_planner_store().versions(mid, cid, ["auto", "named"])]


def version(sub: str, mid: str, cid: str, vid: str) -> dict:
	v = _their_version(studio._mine(sub, mid), cid, vid)
	return {**_version(v), **get_planner_store().version_text(v)}


def name_version(sub: str, mid: str, cid: str, label: str) -> list[dict]:
	"""Keep the chapter as it is now under a name."""
	doc = studio._mine(sub, mid)
	c = doc["chapters"][studio._chapter_index(doc, cid)]
	label = _short(label, "name", LABEL_MAX)
	if not label:
		raise StudioInvalid("Give the version a name.")
	store = get_planner_store()
	if len(store.versions(mid, cid, ["named"])) >= VERSIONS_NAMED_MAX:
		raise StudioConflict("limit", f"A chapter keeps up to {VERSIONS_NAMED_MAX} versions you name. Delete one first.")
	store.add_version(
		mid, cid, kind="named", label=label, title=c["title"], at=_now(), words=c["words"],
		text=get_manuscript_store().get_text(mid, cid),
	)
	return versions(sub, mid, cid)


def delete_version(sub: str, mid: str, cid: str, vid: str) -> list[dict]:
	v = _their_version(studio._mine(sub, mid), cid, vid)
	get_planner_store().delete_versions([v["id"]])
	return versions(sub, mid, cid)


def _keep(mid: str, c: dict, text: dict) -> None:
	"""Keep a chapter's text as it was at its last save. Not twice: nothing is kept while the newest
	version has the same words in it."""
	store = get_planner_store()
	last = store.latest_version(mid, c["id"])
	if not text["paragraphs"] or (last and store.version_text(last) == text):
		return
	store.add_version(mid, c["id"], kind="auto", label="", title=c["title"], at=c["updated_at"], words=c["words"], text=text)
	store.delete_versions([v["id"] for v in store.versions(mid, c["id"], ["auto"])[VERSIONS_AUTO_MAX:]])


def restore_version(sub: str, mid: str, cid: str, vid: str, day: str | None = None) -> dict:
	"""The chapter's text becomes the version's. The text it had is kept as a version first."""
	doc = studio._mine(sub, mid)
	studio._editable(doc)
	c = doc["chapters"][studio._chapter_index(doc, cid)]
	text = get_planner_store().version_text(_their_version(doc, cid, vid))
	_keep(mid, c, get_manuscript_store().get_text(mid, cid))
	return studio.save_chapter(sub, mid, cid, None, text["paragraphs"], text["format"], day, typed=False)


# --- chapters deleted by mistake ---


def deleted(mid: str) -> list[dict]:
	store = get_planner_store()
	cut = (datetime.now(timezone.utc) - timedelta(days=DELETED_DAYS)).isoformat()
	rows = store.versions(mid, None, ["deleted"])
	store.delete_versions([v["id"] for v in rows if v["at"] < cut])
	return [{"id": v["id"], "title": v["title"], "words": v["words"], "at": v["at"]} for v in rows if v["at"] >= cut]


def restore_deleted(sub: str, mid: str, vid: str) -> dict:
	"""Puts a deleted chapter back, after the others. Returns the manuscript."""
	doc = studio._mine(sub, mid)
	studio._editable(doc)
	store = get_planner_store()
	v = store.version(vid)
	if not v or v["manuscript"] != mid or v["kind"] != "deleted":
		raise StudioNotFound("That chapter isn't here any more.")
	out = studio.import_chapters(sub, mid, [{"title": v["title"], **store.version_text(v)}], False)
	if v.get("plan"):
		store.set_chapter(mid, out["chapters"][-1]["id"], v["plan"])
	store.delete_versions([vid])
	return out


# --- called by studio.py as the text changes ---


def chapter_saved(doc: dict, c: dict, words: int, day: str | None, typed: bool) -> None:
	"""Just before a save puts new text, `words` long, in chapter `c` (its meta as it still is): keep
	the text it has when the newest version is old enough, and count the words the save adds or cuts."""
	if typed:
		last = get_planner_store().latest_version(doc["id"], c["id"])
		if last is None or last["at"] < (datetime.now(timezone.utc) - VERSION_EVERY).isoformat():
			_keep(doc["id"], c, get_manuscript_store().get_text(doc["id"], c["id"]))
	before = doc.get("words", 0)
	length_changed(doc, before, before - c["words"] + words, day, typed)


def length_changed(doc: dict, before: int, after: int, day: str | None = None, typed: bool = False) -> None:
	"""The book went from `before` words to `after`. Only typing counts as writing."""
	by = after - before
	if by:
		get_planner_store().wrote(
			doc["owner"], doc["id"], writing_day(day), max(by, 0) if typed else 0, max(-by, 0) if typed else 0, before, after
		)


def chapter_deleted(doc: dict, c: dict, text: dict) -> None:
	store = get_planner_store()
	if text["paragraphs"]:
		store.add_version(
			doc["id"], c["id"], kind="deleted", label="", title=c["title"], at=_now(), words=c["words"], text=text,
			plan=_chapter_plan(store.chapters(doc["id"]).get(c["id"])),
		)
	store.delete_chapter(doc["id"], c["id"])


def book_deleted(mid: str) -> None:
	get_planner_store().delete_book(mid)


def author_erased(sub: str) -> None:
	get_planner_store().delete_author(sub)


# --- progress ---


def set_daily(sub: str, words: int | None) -> int | None:
	if words is not None and not 1 <= words <= DAILY_MAX:
		raise StudioInvalid(f"A day's goal is a number of words from 1 to {DAILY_MAX:,}.")
	get_planner_store().set_daily(sub, words)
	return words


def _streaks(days: list[str], today: str) -> tuple[int, int]:
	"""(the run of writing days up to today, or up to yesterday until something is written today; the
	longest run), from days with words written, oldest first."""
	longest = run = 0
	last: date | None = None
	for d in (date.fromisoformat(x) for x in days):
		run = run + 1 if last and d - last == timedelta(days=1) else 1
		longest, last = max(longest, run), d
	current = run if last and last >= date.fromisoformat(today) - timedelta(days=1) else 0
	return current, longest


def progress(sub: str, days: int, mid: str | None = None, today: str | None = None) -> dict:
	"""Words written each of the last `days` days, on one book or all of them, and how long the work
	was at the end of each day."""
	store = get_planner_store()
	if mid is not None:
		docs = [studio._mine(sub, mid)]
	else:
		docs = get_manuscript_store().by_owner(sub)
	now = date.fromisoformat(writing_day(today))
	window = [(now - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
	rows = store.days(sub, mid)
	by_day: dict[str, dict] = {d: {"day": d, "added": 0, "removed": 0, "words": 0} for d in window}
	written: dict[str, int] = {}
	per_book: dict[str, list[dict]] = {}
	for r in rows:
		per_book.setdefault(r["manuscript"], []).append(r)
		if r["added"]:
			written[r["day"]] = written.get(r["day"], 0) + r["added"]
		if r["day"] in by_day:
			by_day[r["day"]]["added"] += r["added"]
			by_day[r["day"]]["removed"] += r["removed"]
	for doc in docs:
		mine = per_book.get(doc["id"], [])
		# Before the first day on record the book was as long as that day found it.
		length = mine[0]["start"] if mine else doc.get("words", 0)
		i = 0
		for d in window:
			while i < len(mine) and mine[i]["day"] <= d:
				length = mine[i]["words"]
				i += 1
			by_day[d]["words"] += length
	current, longest = _streaks(sorted(written), now.isoformat())
	inside = {d: n for d, n in written.items() if d in by_day}
	best = max(inside.items(), key=lambda kv: kv[1], default=None)
	return {
		"daily": store.daily(sub),
		"today": now.isoformat(),
		"written_today": written.get(now.isoformat(), 0),
		"days": [by_day[d] for d in window],
		"streak": current,
		"longest_streak": longest,
		"written": sum(inside.values()),
		"days_written": len(inside),
		"best": {"day": best[0], "words": best[1]} if best else None,
		# None until bookd has counted anything: the charts say when they start.
		"since": rows[0]["day"] if rows else None,
	}
