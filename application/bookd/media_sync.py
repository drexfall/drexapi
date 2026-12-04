"""Copies bookd covers to ImageKit and narration audio to Cloudflare R2, then
points the catalog at the copies. Safe to re-run: finished items are skipped,
so an interrupted run picks up where it stopped.

	python -m application.bookd.media_sync                  everything
	python -m application.bookd.media_sync --covers         covers only
	python -m application.bookd.media_sync --audio dracula  one book's narration

Run it again after the seed, which resets the URLs to the sources.
Covers need IMAGEKIT_PRIVATE + IMAGEKIT_URL_ENDPOINT; audio needs the R2_* settings.
"""
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

import requests

from infrastructure.bookd.media import (
	R2_PREFIX,
	imagekit_configured,
	imagekit_upload_from_url,
	r2_configured,
	r2_exists,
	r2_put,
)
from infrastructure.config import get_settings
from infrastructure.persistence.bookd import get_catalog_store, mongo_configured

AGENT = {"User-Agent": "bookd-media-sync/1.0"}


def _books(only: set[str]) -> list[dict]:
	return [b for b in get_catalog_store().books() if not only or b["slug"] in only]


def sync_covers(only: set[str]) -> None:
	if not imagekit_configured():
		print("covers: skipped, IMAGEKIT_PRIVATE / IMAGEKIT_URL_ENDPOINT not set")
		return
	endpoint = get_settings().imagekit_url_endpoint
	rows = _books(only)
	todo = [b for b in rows if b.get("cover_url") and not b["cover_url"].startswith(endpoint)]
	print(f"covers: {len(todo)} to upload, {len(rows) - len(todo)} already on ImageKit")

	def one(b: dict) -> None:
		# The full-size cover; ImageKit resizes per request, so the thumbnail would cap quality.
		source = b["cover_url"].removesuffix("cover-thumbnail.jpg") + "cover.jpg" \
			if b["cover_url"].endswith("cover-thumbnail.jpg") else b["cover_url"]
		try:
			url = imagekit_upload_from_url(source, f"{b['slug']}.jpg", "/bookd/covers")
		except Exception as exc:
			print(f"  {b['slug']}: {exc}")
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
