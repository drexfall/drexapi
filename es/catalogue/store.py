"""Mongo collections for the catalogue.

Dates are BSON datetimes (use a tz_aware client).

Unlike the other modules there is no in-memory fallback: search relies on
Mongo text indexes and aggregations. Without MONGODB_URI the catalogue routes
answer 503. Tests point `set_db()` at a throwaway local database.

Pushed catalogue docs keep the scraper's camelCase field names, since that is
also what the catalogue API returns. Read models projected from BOM / alert
events use snake_case like the rest of drexapi.
"""
import threading
from functools import lru_cache

from pymongo import ASCENDING, DESCENDING, TEXT
from pymongo.database import Database

from es.config import get_settings


class CatalogueUnavailable(Exception):
	pass


_override: Database | None = None
_indexed: set[int] = set()
_index_lock = threading.Lock()


def set_db(db: Database | None) -> None:
	"""Force a database (tests). None falls back to settings."""
	global _override
	_override = db
	_client_db.cache_clear()


@lru_cache
def _client_db() -> Database:
	from pymongo import MongoClient
	from pymongo.server_api import ServerApi

	s = get_settings()
	if not s.mongo_uri:
		raise CatalogueUnavailable("MONGODB_URI not configured")
	# tz_aware: dates come back with an offset, so JSON responses are unambiguous UTC
	return MongoClient(s.mongo_uri, server_api=ServerApi("1"), tz_aware=True)[s.mongo_db]


def get_db() -> Database:
	db = _override if _override is not None else _client_db()
	if id(db) not in _indexed:
		with _index_lock:
			if id(db) not in _indexed:
				_ensure_indexes(db)
				_indexed.add(id(db))
	return db


def _ensure_indexes(db: Database) -> None:
	p = db.catalogue_products
	p.create_index([("slug", ASCENDING)], unique=True)
	p.create_index([("category", ASCENDING)])
	p.create_index([("partTokens", ASCENDING)])
	p.create_index([("stats.siteCount", DESCENDING)])
	p.create_index(
		[("name", TEXT), ("aliases", TEXT), ("partTokens", TEXT)],
		weights={"partTokens": 8, "name": 5, "aliases": 2},
		name="search",
	)
	lst = db.catalogue_listings
	lst.create_index([("site", ASCENDING), ("externalId", ASCENDING)], unique=True)
	lst.create_index([("product", ASCENDING)])
	db.catalogue_price_points.create_index([("listing", ASCENDING), ("at", ASCENDING)])
	db.catalogue_runs.create_index([("startedAt", DESCENDING)])
	db.catalogue_search_terms.create_index([("term", ASCENDING)], unique=True)
	db.catalogue_search_terms.create_index([("lastSearchedAt", DESCENDING)])
	db.catalogue_tasks.create_index([("doneAt", ASCENDING), ("createdAt", ASCENDING)])
	db.catalogue_notifications.create_index([("user_id", ASCENDING), ("createdAt", DESCENDING)])
	db.catalogue_boms.create_index([("project_id", ASCENDING), ("updated_at", DESCENDING)])
	db.catalogue_boms.create_index([("items.product", ASCENDING)])
	db.catalogue_alerts.create_index([("project_id", ASCENDING), ("user_id", ASCENDING)])
	db.catalogue_alerts.create_index([("product", ASCENDING)])
	db.catalogue_alerts.create_index([("active", ASCENDING)])
	db.catalogue_project_stores.create_index([("stores_id", ASCENDING)])


# --- small helpers shared by routers / ingest / pricing ---

def meta() -> dict:
	"""Store and category lists, as last pushed by the scraper."""
	return get_db().catalogue_meta.find_one({"_id": "meta"}, {"_id": 0}) or {"sites": [], "categories": []}


def site_name(key: str) -> str:
	return next((s["name"] for s in meta()["sites"] if s["key"] == key), key)


def project_sites(project_id: str) -> list[str] | None:
	"""Stores a project buys from; None means all."""
	doc = get_db().catalogue_project_stores.find_one({"_id": project_id})
	return doc.get("sites") if doc else None
