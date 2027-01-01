"""The author studio: authors write, import and edit their books here, then send them to the admins,
who publish them into the catalog or send them back with a note.

- Only members with author mode on have a studio (author mode needs a confirmed 18+). Family
  children have none.
- A manuscript's status:
    draft              being written; also a published book with edits not yet sent
    in_review          with the admins; no edits until they answer or the author withdraws it
    changes_requested  the admins sent it back with a note
    published          the catalog has this version
- `live`: some version is in the catalog. Editing a live book doesn't touch the catalog; the next
  approval replaces it. Unpublishing switches the catalog book off; it comes back through review.
- On approval the text is copied into the catalog like any imported book (chapter text to R2 when
  configured) under a slug made from the title, kept from the first approval on. The first
  approval also posts "published a new book" to the author's followers (social.post_status).
- Pictures (illustrations in chapters, a page background of the author's own) are uploaded to the
  book first: resized, stripped of their metadata (camera, place) and listed on the manuscript, and
  only pictures on that list can appear in it. They go through review with everything else.

Manuscripts are told apart by id; their owner's Auth0 `sub` never leaves drexapi.
"""

import base64
import binascii
import hashlib
import io
import logging
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import requests
from PIL import Image, ImageOps, UnidentifiedImageError

from application.bookd import epub_export, manuscript_export, queries, social
from application.bookd.visibility import clean_tags, tag_slug
from domain.bookd import chapter_format
from domain.bookd import look as look_rules
from domain.bookd import paper as paper_rules
from domain.bookd.languages import LANGUAGES
from infrastructure.bookd.media import imagekit_configured, imagekit_upload, is_imagekit_url
from infrastructure.persistence.bookd import get_catalog_store, get_reader_store, get_review_store
from infrastructure.persistence.bookd_ops import get_event_store
from infrastructure.persistence.bookd_social import get_follow_store
from infrastructure.persistence.bookd_studio import get_manuscript_store

TITLE_MAX = 200
DESCRIPTION_MAX = 4000
DESCRIPTION_MIN = 20
CHAPTER_TITLE_MAX = 200
CHAPTERS_MAX = 400
PARAGRAPH_MAX = 20_000
CHAPTER_CHARS_MAX = 600_000
BOOK_WORDS_MAX = 1_000_000
# The most a chapter's word target can be.
TARGET_MAX = BOOK_WORDS_MAX
GENRES_MAX = 3
MANUSCRIPTS_MAX = 50
REVIEW_NOTE_MAX = 2000
COVER_BYTES_MAX = 5 * 1024 * 1024
# Pictures in a book: illustrations and a page background. Larger ones are scaled down to IMAGE_EDGE_MAX.
IMAGE_BYTES_MAX = 10 * 1024 * 1024
IMAGE_EDGE_MAX = 2400
IMAGE_PIXELS_MAX = 60_000_000
IMAGES_MAX = 400
STATS_DAYS = 30
# A country with fewer opens than this goes under "elsewhere" in the author's charts, so a handful
# of opens can't point to the few people behind them.
COUNTRY_MIN = 5
COUNTRIES_MAX = 8
# The periods the Insights page offers; past INSIGHT_DAILY_MAX days its chart counts by week.
INSIGHT_DAYS = (7, 30, 90, 365)
INSIGHT_DAILY_MAX = 90
PLATFORMS = ("web", "ios", "android")
# What readers do with a book, as the event store names it, and as Insights names it.
_KINDS = {"book_view": "views", "read": "reads", "download": "downloads", "share": "shares"}
STATUSES = ("draft", "in_review", "changes_requested", "published")
# Shorter than a book's slug could ever be: the app opens `local-...` slugs from the phone.
_RESERVED_PREFIXES = ("local-",)

log = logging.getLogger(__name__)


class StudioInvalid(ValueError):
	"""Bad input: too long, empty, a genre or language bookd doesn't have."""


class StudioNotFound(LookupError):
	pass


class StudioConflict(Exception):
	"""The manuscript isn't in a state that allows this (409); `reason` tells the app which."""

	def __init__(self, reason: str, message: str):
		super().__init__(message)
		self.reason = reason


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


def _cid() -> str:
	return uuid4().hex[:12]


count_words = chapter_format.count_words


# --- cleaning input ---


def _text(value: str | None, what: str, limit: int, required: bool = True) -> str:
	t = " ".join(str(value or "").split())
	if required and not t:
		raise StudioInvalid(f"Give it a {what}.")
	if len(t) > limit:
		raise StudioInvalid(f"The {what} is over {limit:,} characters.")
	return t


def _description(value: str | None) -> str:
	# Paragraph breaks are kept; runs of blank lines and spaces are not.
	lines = [" ".join(line.split()) for line in str(value or "").replace("\r", "").split("\n")]
	text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
	if len(text) > DESCRIPTION_MAX:
		raise StudioInvalid(f"The description is over {DESCRIPTION_MAX:,} characters.")
	return text


def clean_paragraphs(
	paragraphs: list[str], format: list | None = None, image: chapter_format.ImageSize | None = None
) -> tuple[list[str], list | None]:
	"""A chapter's paragraphs and their formatting, tidied (chapter_format.clean_chapter) and checked
	against the limits. `image` sizes the book's uploaded pictures; illustrations need it."""
	try:
		out, format = chapter_format.clean_chapter(paragraphs, format, image)
	except chapter_format.FormatInvalid as exc:
		raise StudioInvalid(str(exc)) from exc
	total = 0
	for p in out:
		if len(p) > PARAGRAPH_MAX:
			raise StudioInvalid(f"A paragraph is over {PARAGRAPH_MAX:,} characters. Break it into smaller ones.")
		total += len(p)
	if total > CHAPTER_CHARS_MAX:
		raise StudioInvalid(f"A chapter is over {CHAPTER_CHARS_MAX:,} characters. Split it into two.")
	return out, format


def _language(code: str | None) -> str:
	code = (code or "en").strip().lower()
	if code not in LANGUAGES:
		raise StudioInvalid("bookd doesn't carry books in that language yet.")
	return code


def _genres(genres: list[str]) -> list[str]:
	known = {g.lower(): g for g in queries.GENRE_ROWS}
	out: list[str] = []
	for g in genres:
		name = known.get(str(g).strip().lower())
		if name is None:
			raise StudioInvalid(f"{g} isn't one of bookd's genres.")
		if name not in out:
			out.append(name)
	if len(out) > GENRES_MAX:
		raise StudioInvalid(f"Pick up to {GENRES_MAX} genres.")
	return out


def _year(year: int | None) -> int | None:
	if year is None:
		return None
	this = datetime.now(timezone.utc).year
	if not 1000 <= year <= this + 1:
		raise StudioInvalid("That year doesn't look right.")
	return year


# --- reading and saving ---


def _store():
	return get_manuscript_store()


def _planner():
	"""Versions and word counts follow the text. Imported here: planner imports this module."""
	from application.bookd import planner

	return planner


def _mine(sub: str, mid: str) -> dict:
	"""The author's own manuscript; someone else's answers as missing, so ids can't be probed."""
	doc = _store().get(mid)
	if not doc or doc["owner"] != sub:
		raise StudioNotFound("That book isn't in your studio.")
	return doc


def _any(mid: str) -> dict:
	doc = _store().get(mid)
	if not doc:
		raise StudioNotFound("No such manuscript.")
	return doc


def _editable(doc: dict) -> None:
	if doc["status"] == "in_review":
		raise StudioConflict("in_review", "It's with the bookd team for review. Withdraw it to make changes.")


def _changed(doc: dict) -> None:
	"""After any edit: a published book now has changes the catalog doesn't."""
	doc["updated_at"] = _now()
	if doc["status"] == "published":
		doc["status"] = "draft"
	if doc.get("live"):
		doc["changed_since_publish"] = True


def _sum_words(doc: dict) -> None:
	doc["words"] = sum(c["words"] for c in doc["chapters"])


def _image_size(doc: dict) -> chapter_format.ImageSize:
	"""Width and height of a picture uploaded to this book, by its URL."""
	known = doc.get("images") or {}
	return lambda url: tuple(known[url]) if url in known else None


def _catalog_book(doc: dict) -> dict | None:
	return queries._books_by_slug().get(doc["slug"]) if doc.get("slug") else None


def _author_of(sub: str) -> dict:
	"""The name a book goes out under: the pen name, else the profile name; and the username."""
	reader = get_reader_store().get_by_sub(sub) or {}
	person = social.person(sub)
	pen = ((reader.get("author") or {}).get("pen_name") or "").strip()
	return {"name": pen or person["name"], "username": person["username"]}


# --- what the API returns ---


def _stats(slugs: list[str]) -> dict[str, dict]:
	if not slugs:
		return {}
	ev = get_event_store()
	views = ev.counts_for_books(STATS_DAYS, slugs, "book_view")
	reads = ev.counts_for_books(STATS_DAYS, slugs, "read")
	downloads = ev.counts_for_books(STATS_DAYS, slugs, "download")
	reviews = get_review_store()
	out = {}
	for slug in slugs:
		summary = reviews.summary(slug)
		out[slug] = {
			"views": views.get(slug, 0),
			"reads": reads.get(slug, 0),
			"downloads": downloads.get(slug, 0),
			"rating": summary.get("average"),
			"ratings": summary.get("count", 0),
		}
	return out


def _days(n: int) -> list[str]:
	"""The last n days, oldest first, in UTC as events are dated."""
	today = datetime.now(timezone.utc).date()
	return [(today - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


def _activity(slugs: list[str]) -> dict:
	"""Readers' activity across the author's published books: each day's opens, reads and readers,
	and where the books were opened. Counts only; countries under COUNTRY_MIN fold together."""
	days = _days(STATS_DAYS)
	if not slugs:
		return {"series": [{"day": d, "views": 0, "reads": 0, "readers": 0} for d in days], "readers": 0, "countries": [], "elsewhere": 0}
	ev = get_event_store()
	per_day: dict[str, dict[str, int]] = {}
	for r in ev.daily(STATS_DAYS, slugs):
		per_day.setdefault(r["day"], {})[r["type"]] = r["n"]
	readers = {r["day"]: r["n"] for r in ev.daily_readers(STATS_DAYS, slugs)}
	places = ev.top(STATS_DAYS, "country", ["book_view", "read"], 250, slugs)
	shown = [p for p in places if p["n"] >= COUNTRY_MIN][:COUNTRIES_MAX]
	return {
		"series": [
			{
				"day": d,
				"views": per_day.get(d, {}).get("book_view", 0),
				"reads": per_day.get(d, {}).get("read", 0),
				"readers": readers.get(d, 0),
			}
			for d in days
		],
		"readers": ev.readers(STATS_DAYS, slugs),
		"countries": [{"code": p["key"], "n": p["n"]} for p in shown],
		"elsewhere": sum(p["n"] for p in places) - sum(p["n"] for p in shown),
	}


def card(doc: dict, stats: dict | None = None) -> dict:
	book = _catalog_book(doc)
	taken_down = bool(doc.get("live") and book and book.get("disabled"))
	return {
		"id": doc["id"],
		"title": doc["title"],
		"cover_url": doc.get("cover_url"),
		"status": doc["status"],
		"live": bool(doc.get("live")) and not taken_down,
		# switched off by an admin, not by the author
		"taken_down": taken_down,
		# where the live version is in the catalog
		"slug": doc.get("slug") if doc.get("live") and not taken_down else None,
		"changed_since_publish": bool(doc.get("changed_since_publish")),
		"review_note": doc.get("review_note"),
		"chapter_count": len(doc["chapters"]),
		"words": doc.get("words", 0),
		"genres": doc.get("genres", []),
		"language": doc.get("language", "en"),
		"created_at": doc["created_at"],
		"updated_at": doc["updated_at"],
		"submitted_at": doc.get("submitted_at"),
		"published_at": doc.get("published_at"),
		"stats": stats,
	}


def view(doc: dict) -> dict:
	slug = doc.get("slug") if doc.get("live") else None
	return {
		**card(doc, _stats([slug]).get(slug) if slug else None),
		"description": doc.get("description", ""),
		"tags": doc.get("tags", []),
		"year": doc.get("year"),
		"paper": doc.get("paper"),
		"look": doc.get("look"),
		"chapters": [
			{
				"id": c["id"],
				"idx": i,
				"title": c["title"],
				"words": c["words"],
				"updated_at": c["updated_at"],
				"paper": c.get("paper"),
				"look": c.get("look"),
				"target": c.get("target"),
			}
			for i, c in enumerate(doc["chapters"])
		],
		"checklist": checklist(doc),
	}


def checklist(doc: dict) -> list[dict]:
	"""What has to be done before it can go to review, in the order the app lists it."""
	empty = [c["title"] for c in doc["chapters"] if c["words"] == 0]
	return [
		{"key": "title", "label": "A title", "done": bool(doc["title"])},
		{
			"key": "description",
			"label": f"A description of at least {DESCRIPTION_MIN} characters",
			"done": len(doc.get("description", "")) >= DESCRIPTION_MIN,
		},
		{"key": "genres", "label": "At least one genre", "done": bool(doc.get("genres"))},
		{"key": "chapters", "label": "At least one chapter", "done": bool(doc["chapters"])},
		{
			"key": "text",
			"label": "Text in every chapter" + (f" ({', '.join(empty[:3])}{'…' if len(empty) > 3 else ''} empty)" if empty else ""),
			"done": bool(doc["chapters"]) and not empty,
		},
		# Optional: books without one get a cover made from the title.
		{"key": "cover", "label": "A cover (optional)", "done": bool(doc.get("cover_url")), "optional": True},
	]


def _ready(doc: dict) -> None:
	missing = [c["label"] for c in checklist(doc) if not c["done"] and not c.get("optional")]
	if missing:
		raise StudioConflict("not_ready", "Before sending it: " + "; ".join(m[0].lower() + m[1:] for m in missing) + ".")


def options() -> dict:
	return {
		"genres": list(queries.GENRE_ROWS),
		"languages": [{"code": c, "name": en, "own_name": own} for c, (en, own) in LANGUAGES.items()],
		"genres_max": GENRES_MAX,
		"description_min": DESCRIPTION_MIN,
		"cover_bytes_max": COVER_BYTES_MAX,
		"image_bytes_max": IMAGE_BYTES_MAX,
		"chapters_max": CHAPTERS_MAX,
	}


def dashboard(sub: str) -> dict:
	docs = _store().by_owner(sub)
	live = [d["slug"] for d in docs if d.get("live") and d.get("slug")]
	stats = _stats(live)
	cards = [card(d, stats.get(d["slug"]) if d.get("slug") in stats else None) for d in docs]
	return {
		"manuscripts": cards,
		"totals": {
			"books": len(docs),
			"live": sum(1 for c in cards if c["live"]),
			"in_review": sum(1 for c in cards if c["status"] == "in_review"),
			"words": sum(d.get("words", 0) for d in docs),
			"views": sum(s["views"] for s in stats.values()),
			"reads": sum(s["reads"] for s in stats.values()),
			"followers": get_follow_store().count_followers(sub),
		},
		"stats_days": STATS_DAYS,
		"activity": _activity(live),
		"options": options(),
	}


def _week(day: str) -> str:
	"""The Monday starting the week a YYYY-MM-DD day falls in."""
	d = datetime.fromisoformat(day).date()
	return (d - timedelta(days=d.weekday())).isoformat()


def insights(sub: str, days: int, mid: str | None = None) -> dict:
	"""The Insights page: readers' activity over the last `days` days, across the author's books or
	on one of them. Every chart's figures come back even when they are all 0, so the page can draw
	its empty charts. Counts only, from readers who share usage; ratings and followers are all time."""
	if days not in INSIGHT_DAYS:
		raise StudioInvalid(f"Pick a period of {', '.join(map(str, INSIGHT_DAYS))} days.")
	docs = _store().by_owner(sub)
	if mid is not None:
		docs = [d for d in docs if d["id"] == mid]
		if not docs:
			raise StudioNotFound("No such book.")
	slugs = [d["slug"] for d in docs if d.get("live") and d.get("slug")]
	ev = get_event_store()
	weekly = days > INSIGHT_DAILY_MAX
	bucket = _week if weekly else (lambda day: day)
	window = _days(days)
	keys = list(dict.fromkeys(bucket(d) for d in window))
	inside = set(window)

	counts = {k: dict.fromkeys(_KINDS.values(), 0) for k in keys}
	readers = dict.fromkeys(keys, 0)
	per_book: dict[str, dict[str, int]] = {}
	places: list[dict] = []
	platforms: dict[str, int] = {}
	unique = 0
	if slugs:
		for r in ev.daily(days, slugs):
			kind = _KINDS.get(r["type"])
			if kind and r["day"] in inside:
				counts[bucket(r["day"])][kind] += r["n"]
		for active in ev.reader_days(days, slugs):
			for k in {bucket(d) for d in active if d in inside}:
				readers[k] += 1
		unique = ev.readers(days, slugs)
		for event, kind in _KINDS.items():
			for slug, n in ev.counts_for_books(days, slugs, event).items():
				per_book.setdefault(slug, {})[kind] = n
		for slug in slugs:
			per_book.setdefault(slug, {})["readers"] = ev.readers(days, [slug])
		places = ev.top(days, "country", ["book_view", "read"], 250, slugs)
		platforms = {p["key"]: p["n"] for p in ev.top(days, "platform", list(_KINDS), len(PLATFORMS), slugs)}

	reviews = get_review_store()
	summaries = {slug: reviews.summary(slug) for slug in slugs}
	histogram = [0] * 10
	for summary in summaries.values():
		histogram = [a + b for a, b in zip(histogram, summary.get("histogram") or [0] * 10)]
	rated = sum(x.get("count", 0) for x in summaries.values())
	mean = sum((x.get("average") or 0) * x.get("count", 0) for x in summaries.values()) / rated if rated else None

	books = []
	for d in docs:
		live = d.get("live") and d.get("slug")
		row = per_book.get(d["slug"], {}) if live else {}
		summary = summaries.get(d["slug"], {}) if live else {}
		books.append({
			"id": d["id"],
			"title": d["title"],
			"live": bool(live),
			**{kind: row.get(kind, 0) for kind in (*_KINDS.values(), "readers")},
			"rating": summary.get("average"),
			"ratings": summary.get("count", 0),
		})
	shown = [p for p in places if p["n"] >= COUNTRY_MIN][:COUNTRIES_MAX]
	return {
		"days": days,
		"book": mid,
		"weekly": weekly,
		"totals": {
			**{kind: sum(c[kind] for c in counts.values()) for kind in _KINDS.values()},
			"readers": unique,
			"rating": round(mean, 1) if mean is not None else None,
			"ratings": rated,
			"followers": get_follow_store().count_followers(sub),
		},
		"series": [{"day": k, **counts[k], "readers": readers[k]} for k in keys],
		"books": books,
		"countries": [{"code": p["key"], "n": p["n"]} for p in shown],
		"elsewhere": sum(p["n"] for p in places) - sum(p["n"] for p in shown),
		"platforms": [{"name": name, "n": platforms.get(name, 0)} for name in PLATFORMS],
		"ratings": {"count": rated, "average": round(mean, 1) if mean is not None else None, "histogram": histogram},
	}


# --- writing ---


def _prepare_chapters(doc: dict, chapters: list[dict]) -> list[tuple[dict, dict]]:
	"""Clean imported or new chapters and check the book's limits; nothing is stored yet. Returns
	(chapter meta, {"paragraphs", "format"}) pairs."""
	if len(doc["chapters"]) + len(chapters) > CHAPTERS_MAX:
		raise StudioInvalid(f"A book can have up to {CHAPTERS_MAX} chapters.")
	now = _now()
	out = []
	for i, c in enumerate(chapters):
		paragraphs, format = clean_paragraphs(c.get("paragraphs") or [], c.get("format"), _image_size(doc))
		title = _text(c.get("title") or f"Chapter {len(doc['chapters']) + i + 1}", "chapter title", CHAPTER_TITLE_MAX)
		meta = {"id": _cid(), "title": title, "words": count_words(paragraphs, format), "updated_at": now}
		out.append((meta, {"paragraphs": paragraphs, "format": format}))
	if doc.get("words", 0) + sum(m["words"] for m, _ in out) > BOOK_WORDS_MAX:
		raise StudioInvalid(f"A book can have up to {BOOK_WORDS_MAX:,} words.")
	return out


def create(sub: str, title: str, language: str | None = None, chapters: list[dict] | None = None) -> dict:
	store = _store()
	if store.count_by_owner(sub) >= MANUSCRIPTS_MAX:
		raise StudioConflict("limit", f"A studio holds up to {MANUSCRIPTS_MAX} books. Delete one you don't need.")
	now = _now()
	doc = {
		"id": uuid4().hex,
		"owner": sub,
		"title": _text(title, "title", TITLE_MAX),
		"description": "",
		"language": _language(language),
		"genres": [],
		"tags": [],
		"year": None,
		"cover_url": None,
		"paper": None,
		"look": None,
		"images": {},
		"status": "draft",
		"slug": None,
		"live": False,
		"review_note": None,
		"chapters": [],
		"words": 0,
		"created_at": now,
		"updated_at": now,
		"submitted_at": None,
		"reviewed_at": None,
		"published_at": None,
		"changed_since_publish": False,
	}
	new = _prepare_chapters(doc, chapters or [])
	for meta, text in new:
		store.put_text(doc["id"], meta["id"], text["paragraphs"], text["format"])
		doc["chapters"].append(meta)
	_sum_words(doc)
	store.add(doc)
	return view(doc)


def get(sub: str, mid: str) -> dict:
	return view(_mine(sub, mid))


def update_details(sub: str, mid: str, fields: dict) -> dict:
	"""Only the fields given change: title, description, language, genres, tags, year, paper, look."""
	doc = _mine(sub, mid)
	_editable(doc)
	if "title" in fields:
		doc["title"] = _text(fields["title"], "title", TITLE_MAX)
	if "description" in fields:
		doc["description"] = _description(fields["description"])
	if "language" in fields:
		doc["language"] = _language(fields["language"])
	if "genres" in fields:
		doc["genres"] = _genres(fields["genres"] or [])
	if "tags" in fields:
		doc["tags"] = clean_tags(fields["tags"] or [])
	if "year" in fields:
		doc["year"] = _year(fields["year"])
	if "paper" in fields:
		try:
			doc["paper"] = paper_rules.clean_paper(fields["paper"], lambda url: url in (doc.get("images") or {}))
		except paper_rules.PaperInvalid as exc:
			raise StudioInvalid(str(exc)) from exc
	if "look" in fields:
		try:
			doc["look"] = look_rules.clean_look(fields["look"])
		except look_rules.LookInvalid as exc:
			raise StudioInvalid(str(exc)) from exc
	_changed(doc)
	_store().save(doc)
	return view(doc)


def import_chapters(sub: str, mid: str, chapters: list[dict], replace: bool) -> dict:
	"""Chapters from a manuscript file (parsed on the device): added after the others, or in place
	of all of them."""
	if not chapters:
		raise StudioInvalid("That file has no chapters in it.")
	store = _store()
	doc = _mine(sub, mid)
	_editable(doc)
	old, length = list(doc["chapters"]), doc.get("words", 0)
	if replace:
		doc["chapters"], doc["words"] = [], 0
	new = _prepare_chapters(doc, chapters)
	for meta, text in new:
		store.put_text(mid, meta["id"], text["paragraphs"], text["format"])
		doc["chapters"].append(meta)
	_sum_words(doc)
	_changed(doc)
	store.save(doc)
	_planner().length_changed(doc, length, doc["words"])
	if replace:
		for c in old:
			_planner().chapter_deleted(doc, c, store.get_text(mid, c["id"]))
			store.delete_text(mid, c["id"])
	return view(doc)


def _chapter_index(doc: dict, cid: str) -> int:
	for i, c in enumerate(doc["chapters"]):
		if c["id"] == cid:
			return i
	raise StudioNotFound("That chapter isn't in this book.")


def _chapter_view(doc: dict, i: int, text: dict) -> dict:
	"""`text`: {"paragraphs", "format"}, as the store gives it."""
	c = doc["chapters"][i]
	return {**c, "idx": i, "paragraphs": text["paragraphs"], "format": text["format"], "editable": doc["status"] != "in_review"}


def add_chapter(sub: str, mid: str, title: str | None, after: str | None) -> dict:
	store = _store()
	doc = _mine(sub, mid)
	_editable(doc)
	[(meta, text)] = _prepare_chapters(doc, [{"title": title, "paragraphs": []}])
	at = _chapter_index(doc, after) + 1 if after else len(doc["chapters"])
	store.put_text(mid, meta["id"], text["paragraphs"], text["format"])
	doc["chapters"].insert(at, meta)
	_changed(doc)
	store.save(doc)
	return _chapter_view(doc, at, text)


def get_chapter(sub: str, mid: str, cid: str) -> dict:
	doc = _mine(sub, mid)
	i = _chapter_index(doc, cid)
	return _chapter_view(doc, i, _store().get_text(mid, cid))


def save_chapter(
	sub: str, mid: str, cid: str, title: str | None, paragraphs: list[str] | None, format: list | None = None,
	day: str | None = None, typed: bool = True,
) -> dict:
	"""New paragraphs replace the chapter's text and its formatting: `format` goes with them (None for
	plain text) and is ignored without them. `day` is the author's own calendar day, for their count of
	words written; `typed` False when the text comes from somewhere else, such as an earlier version."""
	store = _store()
	doc = _mine(sub, mid)
	_editable(doc)
	i = _chapter_index(doc, cid)
	c = doc["chapters"][i]
	if title is not None:
		c["title"] = _text(title, "chapter title", CHAPTER_TITLE_MAX)
	if paragraphs is not None:
		paragraphs, format = clean_paragraphs(paragraphs, format, _image_size(doc))
		words = count_words(paragraphs, format)
		if doc.get("words", 0) - c["words"] + words > BOOK_WORDS_MAX:
			raise StudioInvalid(f"A book can have up to {BOOK_WORDS_MAX:,} words.")
		_planner().chapter_saved(doc, c, words, day, typed)
		store.put_text(mid, cid, paragraphs, format)
		c["words"] = words
		_sum_words(doc)
		text = {"paragraphs": paragraphs, "format": format}
	else:
		text = store.get_text(mid, cid)
	c["updated_at"] = _now()
	_changed(doc)
	store.save(doc)
	return _chapter_view(doc, i, text)


def set_chapter_paper(sub: str, mid: str, cid: str, paper: dict | None) -> dict:
	"""The chapter's own paper (domain.bookd.paper): None to follow the book's."""
	doc = _mine(sub, mid)
	_editable(doc)
	c = doc["chapters"][_chapter_index(doc, cid)]
	try:
		own = paper_rules.clean_chapter_paper(paper, lambda url: url in (doc.get("images") or {}))
	except paper_rules.PaperInvalid as exc:
		raise StudioInvalid(str(exc)) from exc
	if own is None:
		c.pop("paper", None)
	else:
		c["paper"] = own
	_changed(doc)
	_store().save(doc)
	return view(doc)


def set_chapter_look(sub: str, mid: str, cid: str, look: dict | None) -> dict:
	"""The chapter's own fonts and text colour (domain.bookd.look): None to follow the book's."""
	doc = _mine(sub, mid)
	_editable(doc)
	c = doc["chapters"][_chapter_index(doc, cid)]
	try:
		own = look_rules.clean_chapter_look(look)
	except look_rules.LookInvalid as exc:
		raise StudioInvalid(str(exc)) from exc
	if own is None:
		c.pop("look", None)
	else:
		c["look"] = own
	_changed(doc)
	_store().save(doc)
	return view(doc)


def set_chapter_target(sub: str, mid: str, cid: str, target: int | None) -> dict:
	"""The words the author means the chapter to reach, for their own progress; None for none.
	Readers never see it, and it doesn't count as a change to a published book, so it can be set
	while the book is in review too."""
	doc = _mine(sub, mid)
	c = doc["chapters"][_chapter_index(doc, cid)]
	if target is None:
		c.pop("target", None)
	elif not (isinstance(target, int) and 1 <= target <= TARGET_MAX):
		raise StudioInvalid(f"A target is a number of words from 1 to {TARGET_MAX:,}.")
	else:
		c["target"] = target
	_store().save(doc)
	return view(doc)


def delete_chapter(sub: str, mid: str, cid: str) -> dict:
	store = _store()
	doc = _mine(sub, mid)
	_editable(doc)
	i = _chapter_index(doc, cid)
	gone, length = doc["chapters"].pop(i), doc.get("words", 0)
	_sum_words(doc)
	_changed(doc)
	# Kept for planner.DELETED_DAYS, in case it was a mistake, before the text goes.
	_planner().chapter_deleted(doc, gone, store.get_text(mid, cid))
	store.save(doc)
	store.delete_text(mid, cid)
	_planner().length_changed(doc, length, doc["words"])
	return view(doc)


def reorder(sub: str, mid: str, ids: list[str]) -> dict:
	doc = _mine(sub, mid)
	_editable(doc)
	by_id = {c["id"]: c for c in doc["chapters"]}
	if sorted(ids) != sorted(by_id):
		raise StudioInvalid("The new order has to list every chapter once.")
	doc["chapters"] = [by_id[i] for i in ids]
	_changed(doc)
	_store().save(doc)
	return view(doc)


# --- covers ---

_DATA_URL = re.compile(r"^data:[^;,]+;base64,", re.I)


def _image_type(data: bytes) -> tuple[str, str] | None:
	if data[:3] == b"\xff\xd8\xff":
		return "image/jpeg", "jpg"
	if data[:8] == b"\x89PNG\r\n\x1a\n":
		return "image/png", "png"
	if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
		return "image/webp", "webp"
	return None


def set_cover(sub: str, mid: str, image: str, api_root: str) -> dict:
	"""A JPEG, PNG or WebP, base64. To ImageKit when it's configured; otherwise kept in Mongo and
	served by GET /bookd/studio/covers/<id> (the id changes with the image, so it caches for good)."""
	doc = _mine(sub, mid)
	_editable(doc)
	try:
		data = base64.b64decode(_DATA_URL.sub("", image.strip()), validate=True)
	except (binascii.Error, ValueError):
		raise StudioInvalid("That image didn't come through. Try again.")
	if len(data) > COVER_BYTES_MAX:
		raise StudioInvalid(f"Covers can be up to {COVER_BYTES_MAX // (1024 * 1024)} MB.")
	kind = _image_type(data)
	if kind is None:
		raise StudioInvalid("Covers can be JPEG, PNG or WebP images.")
	content_type, ext = kind
	name = f"{mid}-{hashlib.sha256(data).hexdigest()[:16]}.{ext}"
	if imagekit_configured():
		url = imagekit_upload(data, name, "/bookd/authors", content_type)
	else:
		_store().put_cover(name, mid, content_type, data)
		url = f"{api_root.rstrip('/')}/bookd/studio/covers/{name}"
	doc["cover_url"] = url
	_changed(doc)
	_store().save(doc)
	return view(doc)


def remove_cover(sub: str, mid: str) -> dict:
	doc = _mine(sub, mid)
	_editable(doc)
	doc["cover_url"] = None
	_changed(doc)
	_store().save(doc)
	# A live book still shows its cover from the catalog until the next approval; keep the file.
	if not doc.get("live"):
		_store().delete_covers(mid)
	return view(doc)


def cover_file(cover_id: str) -> dict | None:
	return _store().get_cover(cover_id)


# --- pictures in the book ---

_SAVE_AS = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "WEBP": ("image/webp", "webp")}


def _prepare_image(data: bytes) -> tuple[bytes, str, str, int, int]:
	"""A picture made ready for readers: turned upright, scaled down to IMAGE_EDGE_MAX on its long
	side, and saved again in its own format without its metadata (EXIF, which can hold where a photo
	was taken). Returns (bytes, content type, extension, width, height)."""
	Image.MAX_IMAGE_PIXELS = IMAGE_PIXELS_MAX
	try:
		with Image.open(io.BytesIO(data)) as im:
			fmt = im.format
			if fmt not in _SAVE_AS:
				raise StudioInvalid("Pictures can be JPEG, PNG or WebP images.")
			im.seek(0)
			pic = ImageOps.exif_transpose(im)
			pic.load()
	except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as exc:
		if isinstance(exc, StudioInvalid):
			raise
		raise StudioInvalid("That picture couldn't be read. Try a JPEG, PNG or WebP image.") from exc
	pic.thumbnail((IMAGE_EDGE_MAX, IMAGE_EDGE_MAX), Image.Resampling.LANCZOS)
	out = io.BytesIO()
	if fmt == "JPEG":
		pic.convert("RGB").save(out, "JPEG", quality=85, optimize=True, progressive=True)
	elif fmt == "PNG":
		if pic.mode not in ("RGB", "RGBA", "L", "LA", "P"):
			pic = pic.convert("RGBA")
		pic.save(out, "PNG", optimize=True)
	else:
		pic.save(out, "WEBP", quality=85, method=4)
	content_type, ext = _SAVE_AS[fmt]
	return out.getvalue(), content_type, ext, pic.width, pic.height


def upload_image(sub: str, mid: str, image: str, api_root: str) -> dict:
	"""A picture for the book (an illustration or a page background), base64. To ImageKit when it's
	configured; otherwise kept in Mongo and served by GET /bookd/studio/images/<id>. Returns its URL
	and size; the chapter or the page background then refers to it by URL."""
	doc = _mine(sub, mid)
	_editable(doc)
	known = doc.setdefault("images", {})
	if len(known) >= IMAGES_MAX:
		raise StudioConflict("limit", f"A book can have up to {IMAGES_MAX} pictures.")
	try:
		data = base64.b64decode(_DATA_URL.sub("", image.strip()), validate=True)
	except (binascii.Error, ValueError):
		raise StudioInvalid("That picture didn't come through. Try again.")
	if len(data) > IMAGE_BYTES_MAX:
		raise StudioInvalid(f"Pictures can be up to {IMAGE_BYTES_MAX // (1024 * 1024)} MB.")
	if _image_type(data) is None:
		raise StudioInvalid("Pictures can be JPEG, PNG or WebP images.")
	data, content_type, ext, width, height = _prepare_image(data)
	name = f"{mid}-{hashlib.sha256(data).hexdigest()[:16]}.{ext}"
	if imagekit_configured():
		url = imagekit_upload(data, name, "/bookd/authors/pictures", content_type)
	else:
		_store().put_image(name, mid, content_type, data)
		url = f"{api_root.rstrip('/')}/bookd/studio/images/{name}"
	known[url] = [width, height]
	doc["updated_at"] = _now()
	_store().save(doc)
	return {"url": url, "width": width, "height": height}


def image_file(image_id: str) -> dict | None:
	return _store().get_image(image_id)


_OWN_IMAGE = re.compile(r"/bookd/studio/images/([a-f0-9]{32}-[a-f0-9]{16}\.(?:jpg|png|webp))$")


def image_bytes(url: str) -> tuple[bytes, str] | None:
	"""A book's picture and its content type, for putting it in an EPUB: from Mongo when drexapi
	keeps it, else from ImageKit. None when it can't be had."""
	own = _OWN_IMAGE.search(url)
	if own:
		doc = _store().get_image(own.group(1))
		return (bytes(doc["data"]), doc["content_type"]) if doc else None
	if not is_imagekit_url(url):
		return None
	try:
		r = requests.get(url, timeout=15)
	except requests.RequestException:
		return None
	if r.status_code != 200:
		return None
	kind = _image_type(r.content)
	return (r.content, kind[0]) if kind else None


# --- the whole book at once ---


def whole_text(sub: str, mid: str) -> list[dict]:
	"""Every chapter's text, in order: for finding words across the book."""
	doc = _mine(sub, mid)
	store = _store()
	return [{"id": c["id"], "title": c["title"], **store.get_text(mid, c["id"])} for c in doc["chapters"]]


def export(sub: str, mid: str, format: str) -> tuple[bytes, str]:
	"""The manuscript as it is now, as an "epub", "docx" or "txt": (bytes, file name)."""
	doc = _mine(sub, mid)
	store = _store()
	chapters = [
		{"idx": i, "title": c["title"], **store.get_text(mid, c["id"])} for i, c in enumerate(doc["chapters"])
	]
	author = _author_of(sub)["name"]
	name = manuscript_export.file_name(doc["title"], format)
	if format == "epub":
		year = doc.get("year") or datetime.now(timezone.utc).year
		rights = f"© {year} {author}. All rights reserved."
		return epub_export.build({**doc, "slug": mid, "author": author, "rights": rights}, chapters, image=image_bytes), name
	book = {"title": doc["title"], "author": author, "words": doc.get("words", 0)}
	if format == "docx":
		return manuscript_export.docx(book, chapters, image_bytes), name
	return manuscript_export.text(book, chapters), name


# --- review ---


def submit(sub: str, mid: str, rights_confirmed: bool) -> dict:
	doc = _mine(sub, mid)
	if doc["status"] == "in_review":
		raise StudioConflict("in_review", "It's already with the bookd team.")
	if doc["status"] == "published" and doc.get("live"):
		raise StudioConflict("published", "This version is already published. Edit it to send changes.")
	if not rights_confirmed:
		raise StudioInvalid("Confirm that you wrote this book or hold the rights to publish it.")
	_ready(doc)
	doc["status"] = "in_review"
	doc["submitted_at"] = _now()
	doc["review_note"] = None
	doc["rights_confirmed_at"] = doc["submitted_at"]
	_store().save(doc)
	return view(doc)


def withdraw(sub: str, mid: str) -> dict:
	doc = _mine(sub, mid)
	if doc["status"] != "in_review":
		raise StudioConflict("not_in_review", "It isn't waiting for review.")
	doc["status"] = "draft"
	doc["submitted_at"] = None
	doc["updated_at"] = _now()
	_store().save(doc)
	return view(doc)


def unpublish(sub: str, mid: str) -> dict:
	"""Take the book out of the catalog. Readers' places and reviews stay, for if it comes back, and
	whoever bought it can still open it (queries.keeps), unless an admin had switched it off."""
	doc = _mine(sub, mid)
	if not doc.get("live") or not doc.get("slug"):
		raise StudioConflict("not_live", "It isn't published.")
	catalog = get_catalog_store()
	up = not (catalog.book(doc["slug"]) or {}).get("disabled")
	catalog.update_book(doc["slug"], {"disabled": True, "withdrawn_by_author": True, "kept": up})
	queries.refresh_books()
	doc["live"] = False
	doc["changed_since_publish"] = False
	if doc["status"] == "published":
		doc["status"] = "draft"
	doc["updated_at"] = _now()
	_store().save(doc)
	return view(doc)


def delete(sub: str, mid: str) -> None:
	doc = _mine(sub, mid)
	if doc.get("live"):
		raise StudioConflict("live", "It's published. Unpublish it first.")
	_delete(doc)


def _delete(doc: dict) -> None:
	"""The published copy goes too, unless someone bought it: then it stays out of the catalog, with its
	pictures, for them alone (queries.keeps). One an admin switched off goes either way."""
	slug, keep = doc.get("slug"), False
	if slug:
		# Imported here: market imports this module.
		from application.bookd import market

		catalog = get_catalog_store()
		book = catalog.book(slug) or {}
		keep = (not book.get("disabled") or bool(book.get("kept"))) and market.sold(slug)
		if keep:
			catalog.update_book(slug, {"disabled": True, "withdrawn_by_author": True, "hidden_with_owner": False, "kept": True})
		else:
			catalog.delete_book(slug)
		queries.refresh_books()
	_store().delete(doc["id"], pictures=not keep)
	_planner().book_deleted(doc["id"])


def hide_owner(sub: str, hidden: bool) -> None:
	"""Deactivation takes the member's published books out of the catalog; reactivation brings back
	the ones it took (not those an admin or the author switched off). Meanwhile whoever bought one can
	still open it (queries.keeps)."""
	catalog = get_catalog_store()
	changed = False
	for doc in _store().by_owner(sub):
		slug = doc.get("slug")
		book = catalog.book(slug) if doc.get("live") and slug else None
		if not book:
			continue
		if hidden and not book.get("disabled"):
			catalog.update_book(slug, {"disabled": True, "hidden_with_owner": True, "kept": True})
			changed = True
		elif not hidden and book.get("hidden_with_owner"):
			catalog.update_book(slug, {"disabled": False, "hidden_with_owner": False, "kept": False})
			changed = True
	if changed:
		queries.refresh_books()


def erase_owner(sub: str) -> None:
	"""The member deleted their bookd account: their manuscripts and published books go too, but for the
	copies readers bought (_delete)."""
	for doc in _store().by_owner(sub):
		_delete(doc)
	_planner().author_erased(sub)


def owner_of(slug: str) -> str | None:
	"""The sub of a catalog book's author, from its manuscript; None for books bookd imported."""
	b = queries._books_by_slug().get(slug) or get_catalog_store().book(slug)
	mid = (b or {}).get("manuscript")
	doc = _store().get(mid) if mid else None
	return doc["owner"] if doc else None


# --- the admins' side ---


def _with_author(doc: dict, body: dict) -> dict:
	author = _author_of(doc["owner"])
	return {**body, "author": author}


def review_queue(status: str | None, offset: int, limit: int) -> dict:
	store = _store()
	rows = store.by_status(status, offset, limit)
	total = store.count_status(status)
	return {
		"total": total,
		"manuscripts": [_with_author(d, card(d)) for d in rows],
		"next_offset": offset + limit if offset + limit < total else None,
	}


def _sent(mid: str) -> dict:
	"""A manuscript its author has sent at some point; drafts are private to their author."""
	doc = _any(mid)
	if doc["status"] == "draft":
		raise StudioNotFound("No such manuscript.")
	return doc


def admin_get(mid: str) -> dict:
	doc = _sent(mid)
	return _with_author(doc, view(doc))


def admin_chapter(mid: str, cid: str) -> dict:
	doc = _sent(mid)
	i = _chapter_index(doc, cid)
	return _chapter_view(doc, i, _store().get_text(mid, cid))


def _slug_for(doc: dict) -> str:
	if doc.get("slug"):
		return doc["slug"]
	base = tag_slug(doc["title"])[:60].strip("-") or f"book-{doc['id'][:8]}"
	if base.startswith(_RESERVED_PREFIXES):
		base = f"book-{base}"
	catalog = get_catalog_store()
	slug, n = base, 2
	while catalog.book(slug) is not None:
		slug, n = f"{base}-{n}", n + 1
	return slug


def approve(mid: str) -> dict:
	"""Publish the manuscript as it is into the catalog, replacing the version there."""
	store = _store()
	doc = _any(mid)
	if doc["status"] != "in_review":
		raise StudioConflict("not_in_review", "It isn't waiting for review.")
	_ready(doc)
	slug = _slug_for(doc)
	author = _author_of(doc["owner"])
	now = _now()
	year = doc.get("year") or datetime.now(timezone.utc).year
	chapters = [
		{"idx": i, "title": c["title"], "words": c["words"], **store.get_text(mid, c["id"])}
		for i, c in enumerate(doc["chapters"])
	]
	catalog = get_catalog_store()
	old = catalog.book(slug)
	first = old is None and not doc.get("published_at")
	# Chapters first: a reader never sees a book doc pointing at missing chapters.
	catalog.replace_chapters(slug, chapters)
	catalog.upsert_book({
		"slug": slug,
		"title": doc["title"],
		"author": author["name"],
		"author_username": author["username"],
		"description": doc["description"],
		"cover_url": doc.get("cover_url"),
		"paper": doc.get("paper"),
		"look": doc.get("look"),
		"year": year,
		"genres": doc["genres"],
		"tags": doc.get("tags") or [],
		"featured": False,
		"language": doc.get("language", "en"),
		"source": f"author:{mid}",
		"manuscript": mid,
		"rights": f"© {year} {author['name']}. All rights reserved.",
		# A chapter's own paper and look ride with its entry here; the chapter route sends them with the text.
		"chapters": [
			{"idx": i, "title": c["title"], "words": c["words"], **{k: c[k] for k in ("paper", "look") if c.get(k)}}
			for i, c in enumerate(doc["chapters"])
		],
		"chapter_count": len(chapters),
		"words": doc.get("words", 0),
		"tracks": [],
		"has_narration": False,
		# Approval brings back a book its author unpublished.
		"disabled": False,
		"withdrawn_by_author": False,
		"kept": False,
		"published_at": (old or {}).get("published_at") or now,
		"updated_at": now,
	})
	queries.refresh_books()
	doc.update({
		"slug": slug,
		"live": True,
		"status": "published",
		"review_note": None,
		"reviewed_at": now,
		"published_at": doc.get("published_at") or now,
		"changed_since_publish": False,
	})
	store.save(doc)
	if first:
		# The book is out whatever happens here: a failed status mustn't undo the approval.
		try:
			social.post_status("published", doc["owner"], slug)
		except Exception:
			log.exception("studio: couldn't post the published status for %s", slug)
	return _with_author(doc, view(doc))


def request_changes(mid: str, note: str) -> dict:
	doc = _any(mid)
	if doc["status"] != "in_review":
		raise StudioConflict("not_in_review", "It isn't waiting for review.")
	note = (note or "").strip()
	if not note:
		raise StudioInvalid("Tell the author what to change.")
	if len(note) > REVIEW_NOTE_MAX:
		raise StudioInvalid(f"The note is over {REVIEW_NOTE_MAX:,} characters.")
	doc.update({"status": "changes_requested", "review_note": note, "reviewed_at": _now()})
	_store().save(doc)
	return _with_author(doc, view(doc))
