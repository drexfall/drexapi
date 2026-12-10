import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock, Semaphore

import requests

from infrastructure.bookd.media import (
	R2_PREFIX,
	imagekit_configured,
	imagekit_upload,
	is_imagekit_url,
	r2_configured,
	r2_delete,
	r2_exists,
	r2_put,
	r2_url,
)
from infrastructure.persistence.bookd import get_catalog_store, mongo_configured

AGENT = {"User-Agent": "bookd-media-sync/1.0"}

# Narration is stored re-encoded as mono 32 kbps Opus: under half the size of the 64 kbps
# LibriVox MP3s, and it held up against them in blind listening tests.
AUDIO_EXT = "ogg"
AUDIO_MIME = "audio/ogg"
MUX_ARGS: list[str] = []
# For Opus in MP4 instead: AUDIO_EXT = "mp4", AUDIO_MIME = "audio/mp4", MUX_ARGS = ["-movflags", "+faststart"]
ENCODE_ARGS = ["-ac", "1", "-c:a", "libopus", "-b:a", "32k", "-application", "voip"]
# Downloads wait on the network and encodes on the CPU: run more of the first, cap the second.
ENCODE_SLOTS = Semaphore(max(1, (os.cpu_count() or 2) - 2))


def _books(only: set[str], narrated: bool = False) -> list[dict]:
	# books() lists cards; the full doc carries the narration tracks. Fetching every full doc one
	# by one is slow, so the audio sync only fetches books whose card says they have narration.
	store = get_catalog_store()
	slugs = [
		b["slug"] for b in store.books()
		if (not only or b["slug"] in only) and (not narrated or b.get("has_narration"))
	]
	return [d for d in (store.book(s) for s in slugs) if d]


def _download(url: str, headers: dict | None = None, attempts: int = 4) -> bytes:
	"""GET with retries: archive.org drops long downloads part-way and its mirrors blip in DNS."""
	for attempt in range(attempts):
		try:
			with requests.get(url, headers=headers, timeout=(20, 120)) as res:
				if res.status_code == 429 or res.status_code >= 500:
					raise requests.HTTPError(f"{res.status_code} from {url}", response=res)
				res.raise_for_status()
				return res.content
		except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError, requests.HTTPError) as exc:
			retryable = not isinstance(exc, requests.HTTPError) or exc.response is None or exc.response.status_code == 429 or exc.response.status_code >= 500
			if not retryable or attempt == attempts - 1:
				raise
			time.sleep(10 * 2 ** attempt)
	raise AssertionError("unreachable")


def _put(key: str, body: bytes, content_type: str, attempts: int = 4) -> None:
	"""r2_put with retries: a PUT to the same key is idempotent, and uploads over a weak link
	time out or meet R2's occasional 500s."""
	for attempt in range(attempts):
		try:
			return r2_put(key, body, content_type)
		except (requests.ConnectionError, requests.Timeout, RuntimeError):
			if attempt == attempts - 1:
				raise
			time.sleep(10 * 2 ** attempt)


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


def audio_key(slug: str, idx: int) -> str:
	return f"narration/{slug}/{idx + 1:03d}.{AUDIO_EXT}"


def encode_narration(src: bytes) -> bytes:
	"""Re-encode one narration track with ffmpeg. Temp files, not pipes: MP4 output needs to seek."""
	with tempfile.TemporaryDirectory(prefix="bookd-audio-") as tmp:
		inp, out = os.path.join(tmp, "in"), os.path.join(tmp, f"out.{AUDIO_EXT}")
		with open(inp, "wb") as fh:
			fh.write(src)
		cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-y", "-i", inp,
			"-map_metadata", "-1", "-vn", *ENCODE_ARGS, *MUX_ARGS, out]
		res = subprocess.run(cmd, capture_output=True, timeout=1800)
		if res.returncode != 0:
			raise RuntimeError(f"ffmpeg failed: {res.stderr.decode(errors='replace')[-300:]}")
		with open(out, "rb") as fh:
			return fh.read()


def _ffmpeg_ready() -> bool:
	if not shutil.which("ffmpeg"):
		print("audio: skipped, ffmpeg is not installed")
		return False
	encoder = ENCODE_ARGS[ENCODE_ARGS.index("-c:a") + 1]
	listed = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
	if f" {encoder} " not in listed:
		print(f"audio: skipped, this ffmpeg has no {encoder} encoder")
		return False
	return True


def sync_audio(only: set[str], workers: int = 16) -> None:
	"""Store every narration track in R2 in the current format.

	New tracks come from their archive.org URL. Tracks already in R2 in an older format (the
	first sync copied MP3s as-is) are re-encoded from that copy, pointed at the new key, and the
	old object is deleted. Safe to stop and re-run: finished tracks are skipped.
	"""
	if not r2_configured():
		print("audio: skipped, R2_ACCOUNT_ID / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY / R2_BUCKET not set")
		return
	if not _ffmpeg_ready():
		return
	rows = [(b["slug"], t) for b in _books(only, narrated=True) for t in b.get("tracks", []) if t.get("url")]
	todo = [(slug, t) for slug, t in rows if t["url"] != R2_PREFIX + audio_key(slug, t["idx"])]
	# R2 copies first: fast to fetch, and each one frees its MP3. Then archive.org tracks in random
	# order, so concurrent downloads spread over archive.org's per-item servers instead of queueing
	# on the one that holds a single book.
	random.shuffle(todo)
	todo.sort(key=lambda item: not item[1]["url"].startswith(R2_PREFIX))
	from_r2 = sum(t["url"].startswith(R2_PREFIX) for _, t in todo)
	print(f"audio: {len(todo)} tracks to encode ({from_r2} re-encoded from R2, "
		f"{len(todo) - from_r2} from archive.org), {len(rows) - len(todo)} already done")

	lock = Lock()
	progress = {"done": 0, "failed": 0, "in": 0, "out": 0}

	def one(item: tuple[str, dict]) -> None:
		slug, t = item
		key, old = audio_key(slug, t["idx"]), t["url"]
		old_key = old[len(R2_PREFIX):] if old.startswith(R2_PREFIX) else None
		try:
			if not r2_exists(key):
				src = _download(r2_url("GET", old_key, 900)) if old_key else _download(old, AGENT)
				with ENCODE_SLOTS:
					body = encode_narration(src)
				_put(key, body, AUDIO_MIME)
				with lock:
					progress["in"] += len(src)
					progress["out"] += len(body)
			get_catalog_store().set_track_url(slug, t["idx"], f"{R2_PREFIX}{key}")
		except Exception as exc:
			print(f"  {key}: {exc} (kept {old if not old_key else 'r2:' + old_key}; re-run to retry)")
			with lock:
				progress["failed"] += 1
			return
		if old_key and old_key != key:
			try:
				r2_delete(old_key)
			except Exception as exc:
				print(f"  {old_key}: {exc} (orphaned; the track already plays from {key})")
		with lock:
			progress["done"] += 1
			done, src, out = progress["done"], progress["in"], progress["out"]
		if done % 25 == 0:
			ratio = f", {100 * out / src:.0f}% of source size" if src else ""
			print(f"  {done}/{len(todo)} tracks, {src / 1e6:.0f} MB in -> {out / 1e6:.0f} MB out{ratio}")

	with ThreadPoolExecutor(max_workers=workers) as pool:
		list(pool.map(one, todo))
	src, out = progress["in"], progress["out"]
	ratio = f" ({100 * out / src:.0f}% of source size)" if src else ""
	print(f"audio: {progress['done']} done, {progress['failed']} failed; {src / 1e6:.0f} MB in -> {out / 1e6:.0f} MB out{ratio}")


def main(argv: list[str]) -> int:
	if not mongo_configured():
		print("MONGODB_URI is not set: there is no stored catalog to update.")
		return 2
	only = {a for a in argv if not a.startswith("--")}
	want_covers = "--audio" not in argv or "--covers" in argv
	want_audio = "--covers" not in argv or "--audio" in argv
	workers = next((int(a.split("=", 1)[1]) for a in argv if a.startswith("--workers=")), 16)
	if want_covers:
		sync_covers(only)
	if want_audio:
		sync_audio(only, workers)
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
