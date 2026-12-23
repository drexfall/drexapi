"""Whether bookd's database answers, for GET /bookd/health.

Its own client with short timeouts: the stores' clients wait 30 s to find a server, and the app gives
up on a health check after 5. The answer is kept for a few seconds, and only one check runs at a
time (others get the last answer), so every open tab asking every few seconds during an outage
doesn't tie up the server's threads.
"""

import threading
import time

from infrastructure.config import get_settings

# How long an answer is kept.
_FRESH_S = 5.0
_TIMEOUT_MS = 2500

_lock = threading.Lock()
_checking = threading.Lock()
_client = None
_answer: tuple[float, bool] = (0.0, True)


def _ping() -> bool:
	global _client
	from pymongo import MongoClient
	from pymongo.errors import PyMongoError
	from pymongo.server_api import ServerApi

	try:
		if _client is None:
			_client = MongoClient(
				get_settings().mongo_uri,
				server_api=ServerApi("1"),
				serverSelectionTimeoutMS=_TIMEOUT_MS,
				connectTimeoutMS=_TIMEOUT_MS,
				socketTimeoutMS=_TIMEOUT_MS,
			)
		_client.admin.command("ping")
		return True
	except PyMongoError:
		return False


def database_ok() -> bool:
	"""True when bookd keeps its data in memory (no database configured) or its database answers."""
	global _answer
	if not get_settings().mongo_uri:
		return True
	with _lock:
		at, ok = _answer
		if time.monotonic() - at < _FRESH_S:
			return ok
	# Someone else is checking: their answer will do, and the last one meanwhile.
	if not _checking.acquire(blocking=False):
		return ok
	try:
		ok = _ping()
		with _lock:
			_answer = (time.monotonic(), ok)
		return ok
	finally:
		_checking.release()
