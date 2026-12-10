"""Chapter text in Cloudflare R2: one gzip-compressed JSON document per chapter, its paragraphs (a
plain array) or its paragraphs with their formatting (domain.bookd.chapter_format.pack's shape).

Key: books/<slug>/<idx>.json.gz in the private narration bucket. Every request is presigned
server-side for a few minutes and never handed to a client: the chapter route checks the reader's
plan before it reads here, so the text must not be reachable any other way.
"""

import gzip
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor

import requests

from infrastructure.bookd.media import r2_url

# Presigned URLs here live only for the one request that uses them.
_URL_SECONDS = 300
CACHE_SIZE = 500
CACHE_TTL = 600
UPLOAD_WORKERS = 8


def chapter_key(slug: str, idx: int) -> str:
	return f"books/{slug}/{idx}.json.gz"


# A chapter's text as stored: a list of paragraphs, or {"p": paragraphs, "f": format}.
Text = list | dict


def encode(text: Text) -> bytes:
	return gzip.compress(json.dumps(text, ensure_ascii=False, separators=(",", ":")).encode(), 9)


def decode(body: bytes) -> Text:
	# requests un-gzips bodies served with Content-Encoding: gzip; anything else is still compressed.
	if body[:2] == b"\x1f\x8b":
		body = gzip.decompress(body)
	return json.loads(body)


class ChapterNotFound(LookupError):
	pass


class _LRU:
	"""A small thread-safe LRU with a time-to-live per entry."""

	def __init__(self, size: int, ttl: float) -> None:
		self._size, self._ttl = size, ttl
		self._items: OrderedDict[tuple[str, int], tuple[float, Text]] = OrderedDict()
		self._lock = threading.Lock()

	def get(self, key: tuple[str, int]) -> Text | None:
		with self._lock:
			hit = self._items.get(key)
			if hit is None:
				return None
			at, value = hit
			if time.monotonic() - at > self._ttl:
				del self._items[key]
				return None
			self._items.move_to_end(key)
			return value

	def put(self, key: tuple[str, int], value: Text) -> None:
		with self._lock:
			self._items[key] = (time.monotonic(), value)
			self._items.move_to_end(key)
			while len(self._items) > self._size:
				self._items.popitem(last=False)

	def drop(self, key: tuple[str, int]) -> None:
		with self._lock:
			self._items.pop(key, None)


class ChapterTextStore:
	"""put/get/delete chapter text in R2, with an in-process cache in front of get.

	`url_for(method, key)` makes the presigned URL; tests pass one that points at a fake server.
	"""

	def __init__(self, url_for: Callable[[str, str], str] | None = None, *,
				 cache_size: int = CACHE_SIZE, cache_ttl: float = CACHE_TTL, attempts: int = 5) -> None:
		self._url_for = url_for or (lambda method, key: r2_url(method, key, _URL_SECONDS))
		self._cache = _LRU(cache_size, cache_ttl)
		self._attempts = attempts
		self._local = threading.local()

	# --- HTTP, with the same retry rules as infrastructure/bookd/http.py ---

	def _session(self) -> requests.Session:
		s = getattr(self._local, "session", None)
		if s is None:
			s = self._local.session = requests.Session()
		return s

	def _request(self, method: str, key: str, *, body: bytes | None = None, headers: dict | None = None,
				 ok_missing: bool = False) -> requests.Response | None:
		for i in range(1, self._attempts + 1):
			try:
				# Sign per attempt: a retry after a long Retry-After still has a fresh URL.
				res = self._session().request(method, self._url_for(method, key), data=body,
											  headers=headers, timeout=60)
			except requests.RequestException:
				if i >= self._attempts:
					raise
				time.sleep(min(10, 0.5 * 2 ** i))
				continue
			if res.status_code == 404 and ok_missing:
				return None
			if res.status_code == 429 or res.status_code >= 500:
				if i >= self._attempts:
					break
				retry = res.headers.get("Retry-After", "")
				time.sleep(min(60, int(retry)) if retry.isdigit() else min(10, 0.5 * 2 ** i))
				continue
			if not res.ok:
				break
			return res
		raise RuntimeError(f"R2 {method} {key} failed: {res.status_code} {res.text[:300]}")

	# --- the store ---

	def put(self, slug: str, idx: int, text: Text) -> None:
		self._request("PUT", chapter_key(slug, idx), body=encode(text),
					  headers={"Content-Type": "application/json", "Content-Encoding": "gzip"})
		self._cache.put((slug, idx), text)

	def put_many(self, slug: str, chapters: Iterable[tuple[int, Text]]) -> None:
		"""Upload several chapters at once; raises if any upload fails."""
		items = list(chapters)
		with ThreadPoolExecutor(max_workers=UPLOAD_WORKERS) as pool:
			list(pool.map(lambda c: self.put(slug, c[0], c[1]), items))

	def get(self, slug: str, idx: int) -> Text:
		hit = self._cache.get((slug, idx))
		if hit is not None:
			return hit
		res = self._request("GET", chapter_key(slug, idx), ok_missing=True)
		if res is None:
			raise ChapterNotFound(f"{chapter_key(slug, idx)} is not in R2")
		text = decode(res.content)
		self._cache.put((slug, idx), text)
		return text

	def delete(self, slug: str, idx: int) -> None:
		self._cache.drop((slug, idx))
		self._request("DELETE", chapter_key(slug, idx), ok_missing=True)

	def delete_many(self, slug: str, idxs: Iterable[int]) -> None:
		with ThreadPoolExecutor(max_workers=UPLOAD_WORKERS) as pool:
			list(pool.map(lambda i: self.delete(slug, i), list(idxs)))
