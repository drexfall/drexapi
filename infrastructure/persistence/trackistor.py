import re
import threading
from datetime import datetime
from functools import lru_cache

from pymongo import ASCENDING, DESCENDING, TEXT, ReplaceOne, UpdateOne
from pymongo.database import Database

from domain.trackistor.readmodels.store import (
	AlertStore,
	BomStore,
	TrackistorStore,
	NotificationStore,
	ProjectStoresStore,
	SearchTermStore,
	TaskStore,
)
from infrastructure.config import get_settings


class TrackistorUnavailable(Exception):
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
		raise TrackistorUnavailable("MONGODB_URI not configured")
	# tz_aware: dates come back with an offset, so JSON responses are unambiguous UTC
	return MongoClient(s.mongo_uri, server_api=ServerApi("1"), tz_aware=True)[s.mongo_db]


def get_db() -> Database:
	db = _override if _override is not None else _client_db()
	if id(db) not in _indexed:
		with _index_lock:
			if id(db) not in _indexed:
				_rename_legacy_collections(db)
				_ensure_indexes(db)
				_indexed.add(id(db))
	return db


_COLLECTIONS = (
	"alerts", "boms", "listings", "meta", "notifications", "price_points",
	"products", "project_stores", "runs", "search_terms", "tasks",
)


def _rename_legacy_collections(db: Database) -> None:
	"""One-time move of pre-rename catalogue_* collections to trackistor_*.
	Must run before _ensure_indexes, which would create empty new collections."""
	existing = set(db.list_collection_names())
	for c in _COLLECTIONS:
		old, new = f"catalogue_{c}", f"trackistor_{c}"
		if old in existing and new not in existing:
			db[old].rename(new)


def _ensure_indexes(db: Database) -> None:
	p = db.trackistor_products
	p.create_index([("slug", ASCENDING)], unique=True)
	p.create_index([("category", ASCENDING)])
	p.create_index([("partTokens", ASCENDING)])
	p.create_index([("stats.siteCount", DESCENDING)])
	p.create_index(
		[("name", TEXT), ("aliases", TEXT), ("partTokens", TEXT)],
		weights={"partTokens": 8, "name": 5, "aliases": 2},
		name="search",
	)
	lst = db.trackistor_listings
	lst.create_index([("site", ASCENDING), ("externalId", ASCENDING)], unique=True)
	lst.create_index([("product", ASCENDING)])
	db.trackistor_price_points.create_index([("listing", ASCENDING), ("at", ASCENDING)])
	db.trackistor_runs.create_index([("startedAt", DESCENDING)])
	db.trackistor_search_terms.create_index([("term", ASCENDING)], unique=True)
	db.trackistor_search_terms.create_index([("lastSearchedAt", DESCENDING)])
	db.trackistor_tasks.create_index([("doneAt", ASCENDING), ("createdAt", ASCENDING)])
	db.trackistor_notifications.create_index([("user_id", ASCENDING), ("createdAt", DESCENDING)])
	db.trackistor_boms.create_index([("project_id", ASCENDING), ("updated_at", DESCENDING)])
	db.trackistor_boms.create_index([("items.product", ASCENDING)])
	db.trackistor_alerts.create_index([("project_id", ASCENDING), ("user_id", ASCENDING)])
	db.trackistor_alerts.create_index([("product", ASCENDING)])
	db.trackistor_alerts.create_index([("active", ASCENDING)])
	db.trackistor_project_stores.create_index([("stores_id", ASCENDING)])


_NO_ID = {"_id": 0}
_WORD = re.compile(r"[a-z0-9]+")
_POPULAR = [("stats.siteCount", -1), ("stats.inStockCount", -1), ("stats.listingCount", -1)]


def _search_words(q: str) -> str:
	"""Words for the text index. Part numbers are indexed without separators
	("hcsr04"), so "HC-SR04" and "hc sr04" also try the joined form."""
	words = _WORD.findall(q.lower())
	if 1 < len(words) <= 4:
		words.append("".join(words))
	return " ".join(words)


def _compact(q: str) -> str:
	return "".join(_WORD.findall(q.lower()))


class MongoTrackistorStore:
	def __init__(self, db: Database) -> None:
		self._db = db

	# --- ingest writes ---

	def upsert_products(self, docs):
		self._db.trackistor_products.bulk_write(
			[ReplaceOne({"_id": p["id"]}, {"_id": p["id"], **p}, upsert=True) for p in docs], ordered=False
		)

	def upsert_listings(self, docs):
		self._db.trackistor_listings.bulk_write(
			[ReplaceOne({"_id": x["id"]}, {"_id": x["id"], **x}, upsert=True) for x in docs], ordered=False
		)

	def add_price_points(self, docs):
		self._db.trackistor_price_points.bulk_write(
			[UpdateOne({"_id": pt["id"]}, {"$setOnInsert": {"_id": pt["id"], **pt}}, upsert=True) for pt in docs],
			ordered=False,
		)

	def delete_product(self, product_id):
		self._db.trackistor_products.delete_one({"_id": product_id})

	def set_meta(self, meta):
		self._db.trackistor_meta.replace_one({"_id": "meta"}, {"_id": "meta", **meta}, upsert=True)

	def upsert_run(self, run):
		self._db.trackistor_runs.replace_one({"_id": run["id"]}, {"_id": run["id"], **run}, upsert=True)

	# --- meta + runs ---

	def meta(self):
		return self._db.trackistor_meta.find_one({"_id": "meta"}, _NO_ID) or {"sites": [], "categories": []}

	def latest_run(self):
		return self._db.trackistor_runs.find_one({}, _NO_ID, sort=[("startedAt", -1)])

	def runs(self, limit):
		return list(self._db.trackistor_runs.find({}, _NO_ID).sort("startedAt", -1).limit(limit))

	def finished_runs(self, limit):
		return list(
			self._db.trackistor_runs.find({"status": {"$ne": "running"}}, _NO_ID).sort("startedAt", -1).limit(limit)
		)

	# --- products ---

	def product(self, slug_or_id):
		coll = self._db.trackistor_products
		return coll.find_one({"slug": slug_or_id}, _NO_ID) or coll.find_one({"_id": slug_or_id}, _NO_ID)

	def product_exists(self, product_id):
		return self._db.trackistor_products.count_documents({"_id": product_id}, limit=1) > 0

	def products(self, ids, limit=0):
		return list(self._db.trackistor_products.find({"_id": {"$in": list(ids)}}, _NO_ID).limit(limit))

	def search(self, *, q, category, site, in_stock, sort, skip, limit):
		coll = self._db.trackistor_products
		flt: dict = {}
		if category:
			flt["category"] = category
		if in_stock:
			flt["stats.inStockCount"] = {"$gt": 0}
		if site:
			flt["_id"] = {"$in": self._db.trackistor_listings.distinct("product", {"site": site})}
		if sort == "price":
			flt["stats.bestPrice"] = {"$ne": None}

		def run(f: dict, order, projection=None):
			cur = coll.find(f, {"_id": 0, **(projection or {})})
			return list(cur.sort(order).skip(skip).limit(limit)), coll.count_documents(f)

		if not q:
			return run(flt, [("stats.bestPrice", 1)] if sort == "price" else _POPULAR)
		tf = {**flt, "$text": {"$search": _search_words(q)}}
		if sort == "price":
			items, total = run(tf, [("stats.bestPrice", 1)])
		elif sort == "relevance":
			items, total = run(tf, [("score", {"$meta": "textScore"})], {"score": {"$meta": "textScore"}})
		else:
			items, total = run(tf, _POPULAR)
		# the text index needs whole words; fall back to substring search for partial input like "esp3"
		if total == 0:
			rx = {"$regex": re.escape(q), "$options": "i"}
			items, total = run(
				{**flt, "$or": [{"name": rx}, {"aliases": rx}]},
				[("stats.bestPrice", 1)] if sort == "price" else [("stats.siteCount", -1)],
			)
		return items, total

	def suggest(self, q, limit):
		ors: list[dict] = [{"name": {"$regex": re.escape(q), "$options": "i"}}]
		compact = _compact(q)
		if compact:
			ors.append({"partTokens": compact})
		return list(self._db.trackistor_products.find({"$or": ors}, _NO_ID).sort("stats.siteCount", -1).limit(limit))

	def product_count(self):
		return self._db.trackistor_products.estimated_document_count()

	def product_counts_by_category(self):
		pipeline = [{"$group": {"_id": "$category", "n": {"$sum": 1}}}]
		return {r["_id"]: r["n"] for r in self._db.trackistor_products.aggregate(pipeline)}

	# --- listings + price history ---

	def listing_exists(self, listing_id):
		return self._db.trackistor_listings.count_documents({"_id": listing_id}, limit=1) > 0

	def listings_for(self, product_id):
		return list(
			self._db.trackistor_listings.find({"product": product_id}, _NO_ID).sort([("inStock", -1), ("price", 1)])
		)

	def listings_for_products(self, ids, sites):
		q: dict = {"product": {"$in": list(ids)}}
		if sites is not None:
			q["site"] = {"$in": sites}
		return list(
			self._db.trackistor_listings.find(q, {"_id": 0, "product": 1, "site": 1, "price": 1, "inStock": 1, "url": 1})
		)

	def best_offer(self, product_id, sites):
		q: dict = {"product": product_id, "inStock": True}
		if sites is not None:
			q["site"] = {"$in": sites}
		return self._db.trackistor_listings.find_one(q, {"_id": 0, "price": 1, "site": 1}, sort=[("price", 1)])

	def listing_count(self):
		return self._db.trackistor_listings.estimated_document_count()

	def listing_counts_by_site(self):
		pipeline = [{"$group": {"_id": "$site", "n": {"$sum": 1}}}]
		return {r["_id"]: r["n"] for r in self._db.trackistor_listings.aggregate(pipeline)}

	def price_points(self, listing_id, since, limit):
		q: dict = {"listing": listing_id}
		if since:
			q["at"] = {"$gte": since}
		projection = {"_id": 0, "price": 1, "inStock": 1, "at": 1}
		return list(self._db.trackistor_price_points.find(q, projection).sort("at", 1).limit(limit))

	def price_point_before(self, listing_id, at):
		return self._db.trackistor_price_points.find_one(
			{"listing": listing_id, "at": {"$lt": at}}, {"_id": 0, "price": 1, "inStock": 1}, sort=[("at", -1)]
		)


class MongoBomStore:
	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_boms

	def upsert(self, doc):
		self._coll.replace_one({"_id": doc["id"]}, {"_id": doc["id"], **doc}, upsert=True)

	def patch(self, bid, fields):
		self._coll.update_one({"_id": bid}, {"$set": fields})

	def delete(self, bid):
		self._coll.delete_one({"_id": bid})

	def get(self, bid):
		return self._coll.find_one({"_id": bid}, _NO_ID)

	def get_in_project(self, bid, project_id):
		return self._coll.find_one({"_id": bid, "project_id": project_id}, _NO_ID)

	def list_for_project(self, project_id):
		return list(self._coll.find({"project_id": project_id}, _NO_ID).sort("updated_at", -1))

	def ids_using(self, product_id):
		return [d["id"] for d in self._coll.find({"items.product": product_id}, {"_id": 0, "id": 1})]

	def product_ids(self):
		return set(self._coll.distinct("items.product"))


class MongoAlertStore:
	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_alerts

	def upsert(self, doc):
		self._coll.replace_one({"_id": doc["id"]}, {"_id": doc["id"], **doc}, upsert=True)

	def patch(self, aid, fields):
		self._coll.update_one({"_id": aid}, {"$set": fields})

	def delete(self, aid):
		self._coll.delete_one({"_id": aid})

	def get(self, aid):
		return self._coll.find_one({"_id": aid}, _NO_ID)

	def get_in_project(self, aid, project_id):
		return self._coll.find_one({"_id": aid, "project_id": project_id}, _NO_ID)

	def list_for_member(self, project_id, user_id):
		return list(self._coll.find({"project_id": project_id, "user_id": user_id}, _NO_ID).sort("created_at", -1))

	def active(self):
		return list(self._coll.find({"active": True}, _NO_ID))

	def ids_using(self, product_id):
		return [d["id"] for d in self._coll.find({"product": product_id}, {"_id": 0, "id": 1})]

	def active_product_ids(self):
		return set(self._coll.distinct("product", {"active": True}))


class MongoProjectStoresStore:
	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_project_stores

	def upsert(self, project_id, stores_id, sites):
		self._coll.replace_one(
			{"_id": project_id}, {"_id": project_id, "stores_id": stores_id, "sites": sites}, upsert=True
		)

	def set_sites(self, stores_id, sites):
		self._coll.update_one({"stores_id": stores_id}, {"$set": {"sites": sites}})

	def sites_for(self, project_id):
		doc = self._coll.find_one({"_id": project_id})
		return doc.get("sites") if doc else None


class MongoNotificationStore:
	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_notifications

	def add(self, doc):
		self._coll.insert_one({"_id": doc["id"], **{k: v for k, v in doc.items() if k != "id"}})

	def list_for_user(self, user_id, limit):
		rows = self._coll.find({"user_id": user_id}).sort("createdAt", -1).limit(limit)
		return [{"id": r.pop("_id"), **r} for r in rows]

	def unread_count(self, user_id):
		return self._coll.count_documents({"user_id": user_id, "read": False})

	def mark_all_read(self, user_id):
		self._coll.update_many({"user_id": user_id, "read": False}, {"$set": {"read": True}})


class MongoSearchTermStore:
	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_search_terms

	def record(self, term, at):
		self._coll.update_one({"term": term}, {"$inc": {"count": 1}, "$set": {"lastSearchedAt": at}}, upsert=True)

	def popular(self, since, limit):
		return [d["term"] for d in self._coll.find({"lastSearchedAt": {"$gte": since}}).sort("count", -1).limit(limit)]


class MongoTaskStore:
	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_tasks

	def find_pending(self, kind, fields):
		return self._coll.find_one({"kind": kind, "doneAt": None, **fields}, _NO_ID)

	def add(self, doc):
		self._coll.insert_one({"_id": doc["id"], **doc})

	def pending(self):
		return list(self._coll.find({"doneAt": None}, _NO_ID).sort("createdAt", 1))

	def ack(self, ids, at: datetime):
		return self._coll.update_many({"_id": {"$in": ids}, "doneAt": None}, {"$set": {"doneAt": at}}).modified_count


# Adapters only hold a reference to the database, so build them per call; that
# keeps them in step with set_db() and raises TrackistorUnavailable when unconfigured.


def check_available() -> None:
	get_db()


def get_trackistor_store() -> TrackistorStore:
	return MongoTrackistorStore(get_db())


def get_bom_store() -> BomStore:
	return MongoBomStore(get_db())


def get_alert_store() -> AlertStore:
	return MongoAlertStore(get_db())


def get_project_stores_store() -> ProjectStoresStore:
	return MongoProjectStoresStore(get_db())


def get_notification_store() -> NotificationStore:
	return MongoNotificationStore(get_db())


def get_search_term_store() -> SearchTermStore:
	return MongoSearchTermStore(get_db())


def get_task_store() -> TaskStore:
	return MongoTaskStore(get_db())
