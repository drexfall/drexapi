"""The landing page's covers as a few pictures, so a visitor's browser loads those instead of checking
and placing dozens of covers one by one:

- the wall: covers in rows behind the closing questions, which the app tilts and washes out;
- the strips: one row of covers each, soft, for the rows that run above and below the tour's shelf;
- the shelf: the tour's own row, sharp. Its covers press and come in one at a time, so the app shows
  each in a window of its own onto this one picture.

generate() makes them: it downloads the covers, draws the pictures, uploads them to ImageKit and
saves where they are (bookd_landing). A weekly job calls it through POST /bookd/landing/generate.
Visitors never set off any of that: GET /bookd/landing/covers only reads what was saved, and the
pictures come from ImageKit. Until the first generate() there are none and the page does without.

The covers are those of books shown everywhere (not switched off, no country rule) whose picture
downloads. One thing besides the weekly job makes the pictures again: a book on them that has since
been switched off or limited by country, so its cover doesn't stay up until the next week.

Every picture has see-through gaps, so the page's ground shows through in either theme. The app
sizes the pictures from the layouts the list gives, so they can change here alone. A picture's file
name carries the version of the covers it shows, so the picture at a URL never changes and a page
that listed the set before still gets matching ones.
"""

import hashlib
import io
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone

import requests
from PIL import Image, ImageFilter, ImageOps

from application.bookd import queries
from infrastructure.bookd.media import imagekit_configured, imagekit_upload, is_imagekit_url
from infrastructure.persistence.bookd_ops import get_landing_store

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

# The landing tour's own book (the app's components/landing-samples.json): already on the page, so the
# strips and the shelf leave it out. The wall keeps it.
TOUR_BOOKS = frozenset({"pride-and-prejudice"})

# Part of every version: bump it whenever the drawing changes (_wall, _strip, _shelf, _fitter, the
# orders or the WebP settings), so the next generate() uploads new pictures.
RENDER_REVISION = 1
_QUALITY = {"wall": 65, "strip": 70, "shelf": 82}
FOLDER = "/bookd/landing"

# Covers are kept this wide while drawing: as wide as the largest picture's covers.
_SOURCE_WIDTH = 400
_TIMEOUT = (5, 20)
# One cover's whole download, however slowly its host sends it.
_COVER_DEADLINE_S = 30
# Each of the two tries at the covers gives up after this long; covers not in by then are missing.
_DOWNLOAD_ALL_S = 30
_COVER_BYTES_MAX = 15 * 1024 * 1024
_PIXELS_MAX = 50_000_000
_AGENT = {"User-Agent": "bookd-landing-covers/1.0"}
_UPLOAD_TRIES = 3
# The saved list is read from the store at most this often.
_SAVED_TTL_S = 60
# After a book is taken down, wait this long between tries at pictures without it.
_TAKEDOWN_RETRY_S = 600


class Busy(Exception):
	"""The pictures are being made right now."""


class NoImageKit(Exception):
	"""ImageKit isn't configured, so there is nowhere to put the pictures."""


class TooFewCovers(Exception):
	"""Most covers didn't download. What was saved before stays."""


@dataclass(frozen=True)
class Cover:
	book: dict
	# JPEG, _SOURCE_WIDTH wide (or less, if the original is).
	data: bytes


# Held while the pictures are made.
_making = threading.Lock()
_saved_cache: tuple[float, dict | None] | None = None
_takedown_after = 0.0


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


def _version(covers: list[Cover]) -> str:
	"""From the covers themselves and the drawing, so the same covers keep the same pictures."""
	drawing = (
		f"r{RENDER_REVISION}|{_QUALITY}|{WALL}{WALL_COLS}x{WALL_ROWS}/{WALL_SHIFT}"
		f"|{STRIP}{STRIP_COVERS}x{STRIPS}/{STRIP_STEP}/{STRIP_BLUR}|{SHELF}{SHELF_COVERS}|{sorted(TOUR_BOOKS)}"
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


def _download_all(books: list[dict]) -> list[Cover]:
	"""The covers that download, in the books' order. Those that don't come get one more try."""
	got: dict[str, bytes] = {}
	for _ in range(2):
		todo = [b for b in books if b["slug"] not in got]
		if not todo:
			break
		pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="landing-cover")
		try:
			futures = {pool.submit(_download, b["cover_url"]): b["slug"] for b in todo}
			for f in wait(futures, timeout=_DOWNLOAD_ALL_S).done:
				if f.exception() is None and f.result() is not None:
					got[futures[f]] = f.result()
		finally:
			# A slow cover ends by itself (_COVER_DEADLINE_S); nothing waits for it.
			pool.shutdown(wait=False, cancel_futures=True)
	return [Cover(b, got[b["slug"]]) for b in books if b["slug"] in got]


def _less_tour(covers: list[Cover]) -> list[Cover]:
	"""The covers less the tour's own book, unless that leaves none."""
	return [x for x in covers if x.book["slug"] not in TOUR_BOOKS] or covers


def strip_order(covers: list[Cover], index: int) -> list[Cover]:
	pool = _less_tour(covers)
	return [pool[(index * STRIP_STEP + j) % len(pool)] for j in range(STRIP_COVERS)]


def shelf_order(covers: list[Cover]) -> list[Cover]:
	pool = _less_tour(covers)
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


def _wall(covers: list[Cover]) -> bytes:
	fit = _fitter(WALL)
	canvas = _canvas(WALL, WALL_COLS, WALL_ROWS)
	for i in range(WALL_COLS * WALL_ROWS):
		row, col = divmod(i, WALL_COLS)
		_place(canvas, WALL, col, row, fit(covers[(i + row * WALL_SHIFT) % len(covers)]))
	return _webp(canvas, _QUALITY["wall"])


def _strip(covers: list[Cover], index: int) -> bytes:
	fit = _fitter(STRIP)
	canvas = _canvas(STRIP, STRIP_COVERS, 1)
	for j, cover in enumerate(strip_order(covers, index)):
		_place(canvas, STRIP, j, 0, fit(cover))
	# Blurred premultiplied, so the covers' edges soften into the gaps without a dark fringe.
	canvas = canvas.convert("RGBa").filter(ImageFilter.GaussianBlur(STRIP_BLUR)).convert("RGBA")
	return _webp(canvas, _QUALITY["strip"])


def _shelf(covers: list[Cover]) -> bytes:
	fit = _fitter(SHELF)
	canvas = _canvas(SHELF, SHELF_COVERS, 1)
	for j, cover in enumerate(shelf_order(covers)):
		_place(canvas, SHELF, j, 0, fit(cover))
	return _webp(canvas, _QUALITY["shelf"])


def _upload(name: str, version: str, data: bytes) -> str:
	"""The picture's URL on ImageKit. The same name again replaces the file, so a retry is safe."""
	for attempt in range(_UPLOAD_TRIES):
		try:
			url = imagekit_upload(data, f"{name}-{version}.webp", FOLDER, "image/webp")
			# As uploaded: ImageKit would otherwise compress it a second time.
			return f"{url}{'&' if '?' in url else '?'}tr=orig-true"
		except (requests.RequestException, RuntimeError):
			if attempt == _UPLOAD_TRIES - 1:
				raise
			time.sleep(2 ** attempt)
	raise AssertionError("unreachable")


# --- making them ---


def generate() -> dict:
	"""Makes the pictures from today's catalog, puts them on ImageKit and saves where they are. Covers
	unchanged since last time upload nothing. The new list is saved only once every picture is up, so
	a failure leaves the page on the last set. Raises Busy, NoImageKit, TooFewCovers, LookupError
	(no books to show), and whatever ImageKit fails with."""
	if not imagekit_configured():
		raise NoImageKit()
	if not _making.acquire(blocking=False):
		raise Busy()
	try:
		books = _picks(_showable())
		if not books:
			raise LookupError("no covers to show")
		covers = _download_all(books)
		missing = len(books) - len(covers)
		if len(covers) * 2 < len(books):
			raise TooFewCovers(f"Only {len(covers)} of {len(books)} covers downloaded.")
		version = _version(covers)
		saved = get_landing_store().get()
		changed = saved is None or saved["version"] != version
		if changed:
			# Drawn one at a time to keep memory down, each uploading while the next is drawn.
			with ThreadPoolExecutor(max_workers=4, thread_name_prefix="landing-upload") as pool:
				wall = pool.submit(_upload, "wall", version, _wall(covers))
				shelf = pool.submit(_upload, "shelf", version, _shelf(covers))
				strips = [pool.submit(_upload, f"strip-{i}", version, _strip(covers, i)) for i in range(STRIPS)]
			doc = {
				"version": version,
				"wall": {"url": wall.result(), "cols": WALL_COLS, "rows": WALL_ROWS, **_layout(WALL)},
				"strips": {"urls": [f.result() for f in strips], "covers": STRIP_COVERS, **_layout(STRIP)},
				"shelf": {"url": shelf.result(), "covers": SHELF_COVERS, **_layout(SHELF)},
				"shelf_books": [queries.card(x.book) for x in shelf_order(covers)],
				# every book on any of the pictures
				"slugs": [x.book["slug"] for x in covers],
			}
		else:
			doc = saved
		doc = {**doc, "generated_at": datetime.now(timezone.utc).isoformat()}
		get_landing_store().put(doc)
		_remember(doc)
		log.info("landing covers: %s, %d covers, %d missing, %s", version, len(covers), missing, "new" if changed else "unchanged")
		return {
			"version": version, "changed": changed, "covers": len(covers), "missing": missing,
			"generated_at": doc["generated_at"],
		}
	finally:
		_making.release()


def _layout(layout: Layout) -> dict:
	return {"cover_width": layout.cover_width, "cover_height": layout.cover_height, "gap": layout.gap}


# --- reading them ---


def _remember(doc: dict | None) -> None:
	global _saved_cache
	_saved_cache = (time.monotonic(), doc)


def _saved() -> dict | None:
	if _saved_cache is None or time.monotonic() - _saved_cache[0] > _SAVED_TTL_S:
		_remember(get_landing_store().get())
	return _saved_cache[1]


def _takedown() -> None:
	"""Makes the pictures again in the background, without a book that was taken down."""
	global _takedown_after
	if not imagekit_configured() or time.monotonic() < _takedown_after:
		return
	_takedown_after = time.monotonic() + _TAKEDOWN_RETRY_S

	def run() -> None:
		try:
			generate()
		except Busy:
			pass
		except Exception:
			log.exception("landing covers: couldn't take a book off the pictures")

	threading.Thread(target=run, daemon=True, name="landing-takedown").start()


def manifest() -> dict:
	"""What GET /bookd/landing/covers sends: each picture's URL and layout, and the shelf's books in the
	order of its covers. LookupError before the first generate()."""
	doc = _saved()
	if doc is None:
		raise LookupError("no pictures yet")
	showable = {b["slug"] for b in _showable()}
	if showable and not showable.issuperset(doc["slugs"]):
		_takedown()
	return {
		"version": doc["version"],
		"wall": doc["wall"],
		"strips": doc["strips"],
		# The cards as the catalog has them now: a title or an author may have been put right since.
		"shelf": {**doc["shelf"], "books": [queries.card_of(c["slug"]) or c for c in doc["shelf_books"]]},
	}
