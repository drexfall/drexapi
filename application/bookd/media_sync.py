import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

import requests

from infrastructure.bookd.media import (
	R2_PREFIX,
	imagekit_configured,
	imagekit_upload,
	is_imagekit_url,
	r2_configured,
	r2_exists,
	r2_put,
)
from infrastructure.persistence.bookd import get_catalog_store, mongo_configured

AGENT = {"User-Agent": "bookd-media-sync/1.0"}


def _books(only: set[str]) -> list[dict]:
	# books() lists cards; the full doc carries the narration tracks.
	store = get_catalog_store()
	slugs = [b["slug"] for b in store.books() if not only or b["slug"] in only]
	return [d for d in (store.book(s) for s in slugs) if d]


def _download_cover(url: str) -> bytes:
	"""The full-size cover where there is one (ImageKit resizes per request, so the thumbnail
	would cap quality), else the URL as stored."""
	sources = [url.removesuffix("cover-thumbnail.jpg") + "cover.jpg", url] if url.endswith("cover-thumbnail.jpg") else [url]
	for i, source in enumerate(sources):
		res = requests.get(source, headers=AGENT, timeout=60)
		if res.ok and res.headers.get("Content-Type", "").startswith("image/"):
			return res.content
		if i == len(sources) - 1:
			res.raise_for_status()
			raise RuntimeError(f"{source} is not an image ({res.headers.get('Content-Type')})")
	raise AssertionError("unreachable")


def sync_covers(only: set[str]) -> None:
	if not imagekit_configured():
		print("covers: skipped, IMAGEKIT_PRIVATE not set")
		return
	rows = _books(only)
	todo = [b for b in rows if b.get("cover_url") and not is_imagekit_url(b["cover_url"])]
	print(f"covers: {len(todo)} to upload, {len(rows) - len(todo)} already on ImageKit")

	def one(b: dict) -> None:
		try:
			url = imagekit_upload(_download_cover(b["cover_url"]), f"{b['slug']}.jpg", "/bookd/covers")
		except Exception as exc:
			print(f"  {b['slug']}: {exc} (kept {b['cover_url']}; re-run to retry)")
			return
		get_catalog_store().set_cover(b["slug"], url)
		print(f"  {b['slug']} -> {url}")

	with ThreadPoolExecutor(max_workers=4) as pool:
		list(pool.map(one, todo))


def sync_audio(only: set[str]) -> None:
	if not r2_configured():
		print("audio: skipped, R2_ACCOUNT_ID / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY / R2_BUCKET not set")
		return
	rows = [(b["slug"], t) for b in _books(only) for t in b.get("tracks", [])]
	todo = [(slug, t) for slug, t in rows if not t["url"].startswith(R2_PREFIX)]
	print(f"audio: {len(todo)} tracks to copy, {len(rows) - len(todo)} already in R2")

	lock = Lock()
	progress = {"done": 0, "bytes": 0}

	def one(item: tuple[str, dict]) -> None:
		slug, t = item
		key = f"narration/{slug}/{t['idx'] + 1:03d}.mp3"
		try:
			if not r2_exists(key):
				res = requests.get(t["url"], headers=AGENT, timeout=600)
				res.raise_for_status()
				r2_put(key, res.content, "audio/mpeg")
				with lock:
					progress["bytes"] += len(res.content)
			get_catalog_store().set_track_url(slug, t["idx"], f"{R2_PREFIX}{key}")
			with lock:
				progress["done"] += 1
				done = progress["done"]
				if done % 10 == 0 or done == len(todo):
					print(f"  {done}/{len(todo)} tracks, {progress['bytes'] / 1e6:.0f} MB uploaded")
		except Exception as exc:
			print(f"  {key}: {exc} (kept the archive.org URL; re-run to retry)")

	with ThreadPoolExecutor(max_workers=3) as pool:
		list(pool.map(one, todo))


def main(argv: list[str]) -> int:
	if not mongo_configured():
		print("MONGODB_URI is not set: there is no stored catalog to update.")
		return 2
	only = {a for a in argv if not a.startswith("--")}
	want_covers = "--audio" not in argv or "--covers" in argv
	want_audio = "--covers" not in argv or "--audio" in argv
	if want_covers:
		sync_covers(only)
	if want_audio:
		sync_audio(only)
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
