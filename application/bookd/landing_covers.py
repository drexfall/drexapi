"""The landing page's covers as a few pictures, so a visitor's browser loads those instead of checking
and placing dozens of covers one by one. GET /bookd/landing/covers lists them:

- the wall: covers in rows behind the closing questions, which the app tilts and washes out;
- the strips: one row of covers each, soft, for the rows that run above and below the tour's shelf;
- the shelf: the tour's own row, sharp. Its covers press and come in one at a time, so the app shows
  each in a window of its own onto this one picture.

The covers are those of books shown everywhere (not switched off, no country rule) whose picture
downloads. Every picture has see-through gaps, so the page's ground shows through in either theme.
The app sizes the pictures from the layouts the list gives, so they can change here alone.

Covers are downloaded in the background, never while a request waits: once when the server starts
(warm), and again once a week (REFRESH_S) so new books get on. A book on the pictures that is
switched off or limited by country comes off at once: the pictures are made again from the covers
already kept, less that book's. A book with a new cover sets off a download. The covers stay in
memory (small), and so do the pictures made from them, each made the first time it's asked for (the
tour's set right after each download). A restart starts afresh.

A picture URL carries the version of the covers it shows. The set before the current one is kept for
an hour, so a page that listed it still gets matching pictures; an older version gets a 404 "stale"
and the app asks for the list again.
"""

import hashlib
import io
import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, replace

import requests
from PIL import Image, ImageFilter, ImageOps

from application.bookd import queries
from infrastructure.bookd.media import is_imagekit_url

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Layout:
	"""One cover's size in a picture, and the gap between covers (half of it at the picture's edges)."""

	cover_width: int
	cover_height: int
	gap: int

	@property
	def slot(self) -> tuple[int, int]:
		return self.cover_width + self.gap, self.cover_height + self.gap


# Different covers at most; the pictures repeat them.
MAX_BOOKS = 60

WALL = Layout(120, 180, 16)
WALL_COLS = 24
WALL_ROWS = 12
# Each wall row starts this many books on from the one above, so a cover never stacks in a column.
WALL_SHIFT = 3

# Shown at about this size on a laptop, blurred and dimmed, so one pixel a pixel is plenty.
STRIP = Layout(168, 239, 24)
STRIP_COVERS = 24
STRIPS = 8
# Each strip starts this many books on from the one before.
STRIP_STEP = 7
STRIP_BLUR = 2

# Sharp, and big enough for the shelf's widest covers on a high-density laptop screen.
SHELF = Layout(400, 568, 10)
SHELF_COVERS = 18

# The landing tour's own book (the app's components/landing-samples.json): the only book the strips
# and the shelf will leave out. Any other `leave` is ignored, so nobody can make the server draw
# picture after picture by naming books.
TOUR_BOOKS = frozenset({"pride-and-prejudice"})

# Part of every version: bump it whenever the drawing changes (_wall, _strip, _shelf, _fitter, the
# orders or the WebP settings), so browsers holding the old pictures for good fetch the new ones.
RENDER_REVISION = 1
_QUALITY = {"wall": 65, "strip": 70, "shelf": 82}

# How long the covers and pictures are kept before they are downloaded and made again.
REFRESH_S = 7 * 24 * 60 * 60

# Covers are kept this wide: as wide as the largest picture's covers.
_SOURCE_WIDTH = 400
_TIMEOUT = (5, 20)
# One cover's whole download, however slowly its host sends it.
_COVER_DEADLINE_S = 30
# A download of every cover gives up after this long; covers not in by then count as missing.
_DOWNLOAD_ALL_S = 45
_COVER_BYTES_MAX = 15 * 1024 * 1024
_PIXELS_MAX = 50_000_000
_AGENT = {"User-Agent": "bookd-landing-covers/1.0"}
# After a download that missed covers, try once more after this long, in case they were only slow.
_RETRY_MISSING_S = 600
# After a download that failed or got no cover at all, wait this long before the next.
_RETRY_FAILED_S = 120
# A download that misses many more covers than the set it would replace is kept back, and tried
# again this long after, this many times; then it's taken as it is.
_RETRY_SHORT_S = 600
_SHORT_TRIES = 6
# A request that finds no covers yet waits this long for a download under way, well inside the
# app's own 20 s limit; then it gets "not ready" and the app asks again.
_FIRST_WAIT_S = 3.0
# The set before the current one is kept this long, for pictures asked for by its version.
_PREVIOUS_S = 60 * 60
# Pictures kept at once: the current set's and the one before's, for both kinds of `leave`.
_PICTURES_KEPT = 40


class NotReady(Exception):
	"""No covers yet: the first download is under way, or will be tried again soon."""


class Stale(Exception):
	"""A picture asked for by a version that is gone."""


@dataclass(frozen=True)
class Cover:
	book: dict
	# JPEG, _SOURCE_WIDTH wide (or less, if the original is).
	data: bytes


@dataclass(frozen=True)
class Covers:
	"""The covers that downloaded, in wall order. `version` comes from the covers themselves (and the
	drawing), so a download that brings the same covers keeps the pictures and their URLs."""

	covers: tuple[Cover, ...]
	version: str
	built_at: float
	missing: int
	# Whether this download was the second try for covers the one before missed.
	second_try: bool = False


_lock = threading.Lock()
_current: Covers | None = None
_previous: Covers | None = None
_previous_until = 0.0
_downloading = False
# Set whenever no download is running: requests with no covers yet wait on it.
_idle = threading.Event()
_idle.set()
# No download starts before this (time.time()): set after one fails or comes back short.
_next_try = 0.0
_short_tries = 0
# Long-lived, so a refresh doesn't leave a pool behind; each download ends by _COVER_DEADLINE_S.
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="landing-cover")

_pictures_lock = threading.Lock()
_pictures: "OrderedDict[tuple[str, str, str], bytes]" = OrderedDict()


# --- which books, and their covers ---


def _showable() -> list[dict]:
	"""Every book that may be on the pictures: shown everywhere, with a cover."""
	return [
		b for b in queries._books()
		if b.get("cover_url") and not b.get("disabled") and not (b.get("geo") or {}).get("countries")
	]


def _picks(books: list[dict]) -> list[dict]:
	"""Featured books first; the rest in an order that is fixed but not alphabetical, so the pictures
	mix authors and looks instead of opening on the A's."""
	books = sorted(books, key=lambda b: (not b.get("featured"), hashlib.sha256(b["slug"].encode()).digest()))
	return books[:MAX_BOOKS]


def _version(covers: tuple[Cover, ...]) -> str:
	drawing = (
		f"r{RENDER_REVISION}|{_QUALITY}|{WALL}{WALL_COLS}x{WALL_ROWS}/{WALL_SHIFT}"
		f"|{STRIP}{STRIP_COVERS}x{STRIPS}/{STRIP_STEP}/{STRIP_BLUR}|{SHELF}{SHELF_COVERS}"
	)
	h = hashlib.sha256(drawing.encode())
	for x in covers:
		h.update(f"\n{x.book['slug']} ".encode())
		h.update(hashlib.sha256(x.data).digest())
	return h.hexdigest()[:16]


def _source(url: str) -> str:
	"""ImageKit sends the cover already near the size kept; other hosts send the full picture."""
	if not is_imagekit_url(url):
		return url
	return f"{url}{'&' if '?' in url else '?'}tr=w-{_SOURCE_WIDTH},q-90,f-jpg"


def _download(url: str) -> bytes | None:
	"""The cover as a JPEG at most _SOURCE_WIDTH wide, or None if it won't load."""
	if not url.startswith(("https://", "http://")):
		return None
	deadline = time.monotonic() + _COVER_DEADLINE_S
	try:
		with requests.get(_source(url), headers=_AGENT, timeout=_TIMEOUT, stream=True) as res:
			res.raise_for_status()
			data = bytearray()
			for chunk in res.iter_content(64 * 1024):
				data += chunk
				if len(data) > _COVER_BYTES_MAX or time.monotonic() > deadline:
					log.info("landing covers: left out %s (too big or too slow)", url)
					return None
		with Image.open(io.BytesIO(data)) as im:
			if im.width * im.height > _PIXELS_MAX:
				return None
			# A big JPEG decodes at a fraction of its size: far quicker, and still more than enough.
			im.draft("RGB", (_SOURCE_WIDTH, _SOURCE_WIDTH * 2))
			pic = ImageOps.exif_transpose(im).convert("RGB")
		if pic.width > _SOURCE_WIDTH:
			pic = pic.resize((_SOURCE_WIDTH, round(pic.height * _SOURCE_WIDTH / pic.width)), Image.Resampling.LANCZOS)
		out = io.BytesIO()
		pic.save(out, "JPEG", quality=90)
		return out.getvalue()
	except (requests.RequestException, OSError, ValueError, Image.DecompressionBombError) as exc:
		log.info("landing covers: left out %s (%s)", url, exc)
		return None


def _download_all(books: list[dict], second_try: bool) -> Covers:
	started = time.monotonic()
	futures = [_pool.submit(_download, b["cover_url"]) for b in books]
	wait(futures, timeout=_DOWNLOAD_ALL_S)
	got = []
	for f in futures:
		if not f.done():
			f.cancel()
		got.append(f.result() if f.done() and not f.cancelled() and f.exception() is None else None)
	covers = tuple(Cover(b, d) for b, d in zip(books, got) if d is not None)
	missing = len(books) - len(covers)
	log.info("landing covers: %d of %d downloaded in %.1f s", len(covers), len(books), time.monotonic() - started)
	return Covers(covers, _version(covers), time.time(), missing, second_try)


# --- keeping the current set ---


def _gone(c: Covers, showable: list[dict]) -> set[str]:
	"""Books on the pictures that may no longer be shown (switched off, limited by country, taken out)."""
	now = {b["slug"] for b in showable}
	return {x.book["slug"] for x in c.covers if x.book["slug"] not in now}


def _less(c: Covers, slugs: set[str]) -> Covers:
	"""The same covers less those books', as a set of its own."""
	kept = tuple(x for x in c.covers if x.book["slug"] not in slugs)
	return replace(c, covers=kept, version=_version(kept))


def _recovered(c: Covers, showable: list[dict]) -> bool:
	"""Whether a book on the pictures has a new cover since."""
	now = {b["slug"]: b["cover_url"] for b in showable}
	return any(now.get(x.book["slug"], x.book["cover_url"]) != x.book["cover_url"] for x in c.covers)


def _due(c: Covers | None, showable: list[dict]) -> str | None:
	"""Why the covers should be downloaded again, or None."""
	if c is None or not c.covers:
		return "first"
	age = time.time() - c.built_at
	if age > REFRESH_S:
		return "week"
	if _recovered(c, showable):
		return "changed"
	if c.missing and not c.second_try and age > _RETRY_MISSING_S:
		return "missing"
	return None


def _put(new: Covers) -> None:
	"""Makes `new` the current set, keeping the one before for a while. Call with _lock held."""
	global _current, _previous, _previous_until
	if _current is not None and _current.version != new.version:
		_previous, _previous_until = _current, time.time() + _PREVIOUS_S
	_current = new


def _start(why: str, showable: list[dict]) -> None:
	"""Downloads the covers in the background, unless a download is running or must wait. Call with
	_lock held."""
	global _downloading
	if _downloading or time.time() < _next_try:
		return
	books = _picks(showable)
	if not books:
		return
	_downloading = True
	_idle.clear()
	threading.Thread(target=_refresh, args=(books, why == "missing"), daemon=True, name="landing-covers").start()


def _refresh(books: list[dict], second_try: bool) -> None:
	global _downloading, _next_try, _short_tries
	put: Covers | None = None
	try:
		got = _download_all(books, second_try)
		with _lock:
			now = time.time()
			current = _current
			short = (
				current is not None
				and bool(current.covers)
				and got.missing > max(2, len(books) // 10)
				and got.missing > current.missing
				and _short_tries < _SHORT_TRIES
			)
			if not got.covers:
				# Nothing came: keep what there is, and wait before trying again.
				_next_try = now + _RETRY_FAILED_S
			elif short:
				# Far fewer covers than the set it would replace: a host is having a bad moment.
				_short_tries += 1
				_next_try = now + _RETRY_SHORT_S
				log.warning("landing covers: kept the last set; this download missed %d", got.missing)
			else:
				_short_tries = 0
				_next_try = 0.0
				_put(got)
				put = got
	except Exception:
		log.exception("landing covers: download failed")
		with _lock:
			_next_try = time.time() + _RETRY_FAILED_S
	finally:
		with _lock:
			_downloading = False
		_idle.set()
	if put is not None:
		_draw_tour_set(put)


def warm() -> None:
	"""Starts the first download at server start, so the first visitor doesn't wait for it. Returns at
	once: reading the catalog can itself take a while."""

	def run() -> None:
		try:
			showable = _showable()
		except Exception:
			log.exception("landing covers: couldn't read the catalog to warm up")
			return
		with _lock:
			_start("first", showable)

	threading.Thread(target=run, daemon=True, name="landing-warm").start()


def covers(wait_s: float = _FIRST_WAIT_S) -> Covers:
	"""The current covers. Starts a download in the background when one is due. Raises NotReady
	when there are none yet (after waiting up to `wait_s` for a download under way), LookupError when
	there are no books to show at all."""
	showable = _showable()
	if not _picks(showable):
		raise LookupError("no covers to show")
	with _lock:
		current = _current
		if current is not None and current.covers:
			gone = _gone(current, showable)
			if gone:
				# Taken down: off the pictures now, from the covers already here.
				current = _less(current, gone)
				_put(current)
				log.info("landing covers: took off %s", ", ".join(sorted(gone)))
				if current.covers:
					threading.Thread(target=_draw_tour_set, args=(current,), daemon=True, name="landing-draw").start()
		why = _due(current, showable)
		if why:
			_start(why, showable)
	if current is not None and current.covers:
		return current
	_idle.wait(wait_s)
	with _lock:
		current = _current
	if current is None or not current.covers or _gone(current, showable):
		raise NotReady()
	return current


def resolve(v: str | None) -> Covers:
	"""The covers a picture URL names: the current set, or the one before while it's kept and has no
	book taken down. Raises Stale for any other version (and NotReady, LookupError as covers())."""
	c = covers()
	if not v or v == c.version:
		return c
	with _lock:
		prev, until = _previous, _previous_until
	if prev is not None and prev.version == v and time.time() < until and prev.covers:
		if not _gone(prev, _showable()):
			return prev
	raise Stale()


def leave_of(c: Covers, leave: str | None) -> str:
	"""`leave` if it names the tour's book and that book is on the covers, else ""."""
	if leave in TOUR_BOOKS and any(x.book["slug"] == leave for x in c.covers):
		return leave
	return ""


def _without(c: Covers, leave: str) -> tuple[Cover, ...]:
	"""The covers less the book `leave`, unless that leaves none."""
	rest = tuple(x for x in c.covers if x.book["slug"] != leave)
	return rest or c.covers


def strip_order(c: Covers, leave: str, index: int) -> list[Cover]:
	pool = _without(c, leave)
	return [pool[(index * STRIP_STEP + j) % len(pool)] for j in range(STRIP_COVERS)]


def shelf_order(c: Covers, leave: str) -> list[Cover]:
	pool = _without(c, leave)
	return [pool[j % len(pool)] for j in range(SHELF_COVERS)]


# --- the pictures ---


def _canvas(layout: Layout, cols: int, rows: int) -> Image.Image:
	w, h = layout.slot
	return Image.new("RGBA", (cols * w, rows * h), (0, 0, 0, 0))


def _place(canvas: Image.Image, layout: Layout, col: int, row: int, cover: Image.Image) -> None:
	w, h = layout.slot
	canvas.paste(cover, (col * w + layout.gap // 2, row * h + layout.gap // 2))


def _fitter(layout: Layout):
	"""Opens a cover cut to fill one slot (as contentFit "cover" would), once per cover."""
	done: dict[int, Image.Image] = {}

	def fit(cover: Cover) -> Image.Image:
		got = done.get(id(cover))
		if got is None:
			with Image.open(io.BytesIO(cover.data)) as im:
				got = ImageOps.fit(im.convert("RGB"), (layout.cover_width, layout.cover_height), Image.Resampling.LANCZOS)
			done[id(cover)] = got
		return got

	return fit


def _webp(canvas: Image.Image, quality: int) -> bytes:
	out = io.BytesIO()
	canvas.save(out, "WEBP", quality=quality, alpha_quality=100, method=4)
	return out.getvalue()


def _wall(c: Covers) -> bytes:
	fit = _fitter(WALL)
	canvas = _canvas(WALL, WALL_COLS, WALL_ROWS)
	for i in range(WALL_COLS * WALL_ROWS):
		row, col = divmod(i, WALL_COLS)
		_place(canvas, WALL, col, row, fit(c.covers[(i + row * WALL_SHIFT) % len(c.covers)]))
	return _webp(canvas, _QUALITY["wall"])


def _strip(c: Covers, leave: str, index: int) -> bytes:
	fit = _fitter(STRIP)
	canvas = _canvas(STRIP, STRIP_COVERS, 1)
	for j, cover in enumerate(strip_order(c, leave, index)):
		_place(canvas, STRIP, j, 0, fit(cover))
	# Blurred premultiplied, so the covers' edges soften into the gaps without a dark fringe.
	canvas = canvas.convert("RGBa").filter(ImageFilter.GaussianBlur(STRIP_BLUR)).convert("RGBA")
	return _webp(canvas, _QUALITY["strip"])


def _shelf(c: Covers, leave: str) -> bytes:
	fit = _fitter(SHELF)
	canvas = _canvas(SHELF, SHELF_COVERS, 1)
	for j, cover in enumerate(shelf_order(c, leave)):
		_place(canvas, SHELF, j, 0, fit(cover))
	return _webp(canvas, _QUALITY["shelf"])


def picture_names() -> list[str]:
	return ["wall", "shelf", *(f"strip-{i}" for i in range(STRIPS))]


def draw(c: Covers, name: str, leave: str) -> bytes:
	"""Picture `name` ("wall", "shelf" or "strip-<0..STRIPS-1>") of the covers `c`, less the book
	`leave` (from leave_of) on the shelf and strips. Made once and kept. KeyError for no such name."""
	if name == "wall":
		leave = ""
		make = lambda: _wall(c)  # noqa: E731
	elif name == "shelf":
		make = lambda: _shelf(c, leave)  # noqa: E731
	elif name.startswith("strip-") and name[6:].isdigit() and int(name[6:]) < STRIPS:
		index = int(name[6:])
		make = lambda: _strip(c, leave, index)  # noqa: E731
	else:
		raise KeyError(name)
	key = (c.version, name, leave)
	# One picture made at a time: each takes well under a second, and this bounds the work.
	with _pictures_lock:
		data = _pictures.get(key)
		if data is None:
			started = time.monotonic()
			data = make()
			log.info("landing covers: made %s (%d KB) in %.2f s", name, len(data) // 1024, time.monotonic() - started)
			_pictures[key] = data
			while len(_pictures) > _PICTURES_KEPT:
				_pictures.popitem(last=False)
		else:
			_pictures.move_to_end(key)
	return data


def _draw_tour_set(c: Covers) -> None:
	"""Makes the pictures the landing page asks for, right after a download, so no visitor waits on them."""
	try:
		for tour in TOUR_BOOKS:
			leave = leave_of(c, tour)
			for name in picture_names():
				draw(c, name, leave)
	except Exception:
		log.exception("landing covers: drawing the tour's pictures failed")


def _layout(layout: Layout) -> dict:
	return {"cover_width": layout.cover_width, "cover_height": layout.cover_height, "gap": layout.gap}


def manifest(leave: str | None = None) -> dict:
	"""What GET /bookd/landing/covers sends: each picture's path (under /bookd) and layout, and the
	shelf's books in the order of its covers. `leave`: the tour's own book, which the strips and the
	shelf leave out; the wall keeps it. Raises as covers()."""
	c = covers()
	leave_ = leave_of(c, leave)
	v = c.version
	also = f"&leave={leave_}" if leave_ else ""
	return {
		"version": v,
		"wall": {"url": f"/landing/wall?v={v}", "cols": WALL_COLS, "rows": WALL_ROWS, **_layout(WALL)},
		"strips": {
			"urls": [f"/landing/strips/{i}?v={v}{also}" for i in range(STRIPS)],
			"covers": STRIP_COVERS,
			**_layout(STRIP),
		},
		"shelf": {
			"url": f"/landing/shelf?v={v}{also}",
			"covers": SHELF_COVERS,
			**_layout(SHELF),
			# The cards as the catalog has them now: a title or an author may have been put right since.
			"books": [queries.card_of(x.book["slug"]) or queries.card(x.book) for x in shelf_order(c, leave_)],
		},
	}
