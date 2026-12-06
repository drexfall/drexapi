"""A polite HTTP client for the catalog importers.

Every source here is a free public service. Requests to one host go out one or a few at a
time with a pause between them, and a 429 or 5xx waits (honouring Retry-After) and tries again.
"""

import threading
import time
from urllib.parse import urlparse

import requests

UA = "bookd-catalog/0.3 (public-domain catalog import; python-requests)"

# Seconds between requests to one host, and how many may run at once.
_POLICY: dict[str, tuple[float, int]] = {
	"www.gutenberg.org": (1.0, 1),
	"gutendex.com": (0.5, 1),
	"www.wikidata.org": (0.5, 1),
	"query.wikidata.org": (2.0, 1),
	"api.github.com": (0.5, 1),
	"codeload.github.com": (0.2, 3),
	"raw.githubusercontent.com": (0.0, 6),
	"www.aozora.gr.jp": (0.5, 2),
}
_WIKI_POLICY = (0.25, 2)
_DEFAULT = (0.2, 4)

_local = threading.local()
_locks: dict[str, tuple[threading.Semaphore, threading.Lock, list[float]]] = {}
_locks_guard = threading.Lock()


def _policy(host: str) -> tuple[float, int]:
	if host in _POLICY:
		return _POLICY[host]
	if host.endswith(".wikisource.org"):
		return _WIKI_POLICY
	return _DEFAULT


def _gate(host: str):
	with _locks_guard:
		if host not in _locks:
			_locks[host] = (threading.Semaphore(_policy(host)[1]), threading.Lock(), [0.0])
		return _locks[host]


def _session() -> requests.Session:
	s = getattr(_local, "session", None)
	if s is None:
		s = requests.Session()
		s.headers["User-Agent"] = UA
		_local.session = s
	return s


def get(url: str, *, params: dict | None = None, headers: dict | None = None,
		timeout: float = 60, attempts: int = 6, stream: bool = False, data: dict | None = None) -> requests.Response:
	"""GET (or POST, given data) with per-host pacing and retries. Raises for a final 4xx/5xx."""
	host = urlparse(url).netloc
	gap = _policy(host)[0]
	sem, lock, last = _gate(host)
	for i in range(1, attempts + 1):
		with sem:
			with lock:
				wait = last[0] + gap - time.monotonic()
				if wait > 0:
					time.sleep(wait)
				last[0] = time.monotonic()
			try:
				res = _session().request("POST" if data is not None else "GET", url, params=params, data=data,
										 headers=headers, timeout=timeout, stream=stream)
			except requests.RequestException:
				if i >= attempts:
					raise
				time.sleep(2 * i)
				continue
		if res.status_code == 429 or res.status_code >= 500:
			if i >= attempts:
				res.raise_for_status()
			retry = res.headers.get("Retry-After", "")
			time.sleep(min(120, int(retry)) if retry.isdigit() else 5 * i)
			continue
		res.raise_for_status()
		return res
	raise AssertionError("unreachable")


def get_json(url: str, **kw) -> dict:
	return get(url, **kw).json()


def get_text(url: str, **kw) -> str:
	return get(url, **kw).text
