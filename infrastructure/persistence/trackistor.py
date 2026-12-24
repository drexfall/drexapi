import re
import threading
from datetime import datetime
from functools import lru_cache

from pymongo import ASCENDING, DESCENDING, TEXT, ReplaceOne, UpdateOne
from pymongo.database import Database

from domain.trackistor.readmodels.store import (
	AdminLogStore,
	AlertStore,
	BomStore,
	MatchReviewStore,
	MemberStore,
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
	lst.create_index([("matchMethod", ASCENDING), ("matchScore", ASCENDING)])
	db.trackistor_price_points.create_index([("listing", ASCENDING), ("at", ASCENDING)])
	db.trackistor_runs.create_index([("startedAt", DESCENDING)])
	db.trackistor_search_terms.create_index([("term", ASCENDING)], unique=True)
	db.trackistor_search_terms.create_index([("lastSearchedAt", DESCENDING)])
	db.trackistor_tasks.create_index([("doneAt", ASCENDING), ("createdAt", ASCENDING)])
	db.trackistor_notifications.create_index([("user_id", ASCENDING), ("createdAt", DESCENDING)])
	db.trackistor_boms.create_index([("project_id", ASCENDING), ("updated_at", DESCENDING)])
	db.trackistor_boms.create_index([("created_by", ASCENDING), ("updated_at", DESCENDING)])
	db.trackistor_boms.create_index([("items.product", ASCENDING)])
	db.trackistor_alerts.create_index([("project_id", ASCENDING), ("user_id", ASCENDING)])
	db.trackistor_alerts.create_index([("product", ASCENDING)])
	db.trackistor_alerts.create_index([("active", ASCENDING)])
	db.trackistor_project_stores.create_index([("stores_id", ASCENDING)])
	db.trackistor_members.create_index([("lastSeenAt", DESCENDING)])
	db.trackistor_members.create_index([("username", ASCENDING)])


_NO_ID = {"_id": 0}
# "0.96" and "3.3v" are one word each
_WORD = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)*")
_POPULAR = [("stats.siteCount", -1), ("stats.inStockCount", -1), ("stats.listingCount", -1)]


def _words(q: str) -> list[str]:
	return _WORD.findall(q.lower().replace("\u00b5", "u").replace("\u03bc", "u").replace("\u03c9", " ohm"))


def _root(word: str) -> str:
	"""The part a word shares with its other forms: "wires" and "wire", "charger" and "charging"."""
	if len(word) > 4 and word.endswith("ies"):
		return word[:-3]
	if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
		word = word[:-1]
	for end in ("ing", "er"):
		if len(word) > 6 and word.endswith(end):
			return word[: -len(end)]
	return word


def _every_word(q: str) -> str:
	"""A text search for parts that contain every word: it leaves out parts without the quoted ones.
	The plain words find the parts to look at and score them."""
	words = _words(q)
	return " ".join([*(f'"{_root(w)}"' for w in words), *words])


def _any_word(q: str) -> str:
	"""Words for the text index. Part numbers are indexed without separators
	("hcsr04"), so "HC-SR04" and "hc sr04" also try the joined form."""
	words = _words(q)
	if 1 < len(words) <= 4:
		words.append("".join(words))
	return " ".join(words)


# Best match: how well the words fit, then parts you can buy, sold by more stores. "Holder for X" and
# other accessories go below X itself.
_RANK = {
	"$multiply": [
		{"$meta": "textScore"},
		{"$cond": [{"$gt": ["$stats.inStockCount", 0]}, 1, 0.6]},
		{"$add": [1, {"$multiply": [0.15, {"$ifNull": ["$stats.siteCount", 0]}]}]},
		{"$cond": [{"$ifNull": ["$attrs.acc", False]}, 0.7, 1]},
	]
}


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
		if site:
			# "in stock" with a store chosen means in stock at that store
			offer = {"site": site, **({"inStock": True} if in_stock else {})}
			flt["_id"] = {"$in": self._db.trackistor_listings.distinct("product", offer)}
		elif in_stock:
			flt["stats.inStockCount"] = {"$gt": 0}
		if sort == "price":
			flt["stats.bestPrice"] = {"$ne": None}
		order = [("stats.bestPrice", 1)] if sort == "price" else _POPULAR

		def run(f: dict):
			return list(coll.find(f, _NO_ID).sort([*order, ("_id", 1)]).skip(skip).limit(limit)), coll.count_documents(f)

		def ranked(f: dict):
			rows = coll.aggregate([
				{"$match": f}, {"$set": {"rank": _RANK}}, {"$sort": {"rank": -1, "_id": 1}},
				{"$skip": skip}, {"$limit": limit}, {"$unset": ["_id", "rank"]},
			])
			return list(rows), coll.count_documents(f)

		if not q:
			return run(flt)
		if _words(q):
			for words in (_every_word(q), _any_word(q)):
				f = {**flt, "$text": {"$search": words}}
				items, total = ranked(f) if sort == "relevance" else run(f)
				if total:
					return items, total
		# the text index needs one whole word; fall back to substring search for partial input like "esp3"
		rx = {"$regex": re.escape(q), "$options": "i"}
		return run({**flt, "$or": [{"name": rx}, {"aliases": rx}]})

	def product_count(self):
		return self._db.trackistor_products.estimated_document_count()

	def product_counts_by_category(self):
		pipeline = [{"$group": {"_id": "$category", "n": {"$sum": 1}}}]
		return {r["_id"]: r["n"] for r in self._db.trackistor_products.aggregate(pipeline)}

	# --- listings + price history ---

	def listing(self, listing_id):
		return self._db.trackistor_listings.find_one({"_id": listing_id}, _NO_ID)

	def listings(self, ids):
		return list(self._db.trackistor_listings.find({"_id": {"$in": list(ids)}}, {"_id": 0, "info": 0}))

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

	def uncertain_listings(self, below, skipped, skip, limit):
		q: dict = {"matchMethod": "auto", "matchScore": {"$lt": below}}
		if skipped:
			# leave out this offer on this part only: a later regroup needs a fresh look
			q["$nor"] = [{"_id": listing, "product": product} for listing, product in skipped]
		coll = self._db.trackistor_listings
		rows = coll.find(q, {"_id": 0, "info": 0}).sort([("matchScore", 1), ("_id", 1)]).skip(skip).limit(limit)
		return list(rows), coll.count_documents(q)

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

	def get_owned(self, bid, owner):
		return self._coll.find_one({"_id": bid, "created_by": owner}, _NO_ID)

	def list_for_owner(self, owner):
		return list(self._coll.find({"created_by": owner}, _NO_ID).sort("updated_at", -1))

	def count(self):
		return self._coll.estimated_document_count()

	def count_for_owner(self, owner):
		return self._coll.count_documents({"created_by": owner})

	def usage_by_owner(self, owners):
		pipeline = [
			{"$match": {"created_by": {"$in": list(owners)}}},
			{"$group": {
				"_id": "$created_by", "lists": {"$sum": 1},
				"parts": {"$sum": {"$size": "$items"}}, "changedAt": {"$max": "$updated_at"},
			}},
		]
		return {r.pop("_id"): r for r in self._coll.aggregate(pipeline)}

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

	def ids_for_user(self, user_id):
		return [d["id"] for d in self._coll.find({"user_id": user_id}, {"_id": 0, "id": 1})]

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

	def delete_for_user(self, user_id):
		self._coll.delete_many({"user_id": user_id})


class MongoSearchTermStore:
	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_search_terms

	def record(self, term, at):
		self._coll.update_one({"term": term}, {"$inc": {"count": 1}, "$set": {"lastSearchedAt": at}}, upsert=True)

	def popular(self, since, limit):
		return [d["term"] for d in self.top(since, limit)]

	def top(self, since, limit):
		return list(self._coll.find({"lastSearchedAt": {"$gte": since}}, _NO_ID).sort([("count", -1), ("term", 1)]).limit(limit))


class MongoTaskStore:
	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_tasks

	def find_pending(self, kind, fields):
		return self._coll.find_one({"kind": kind, "doneAt": None, **fields}, _NO_ID)

	def add(self, doc):
		self._coll.insert_one({"_id": doc["id"], **doc})

	def pending(self):
		return list(self._coll.find({"doneAt": None}, _NO_ID).sort("createdAt", 1))

	def cancel(self, task_id):
		return self._coll.find_one_and_delete({"_id": task_id, "doneAt": None}, projection=_NO_ID)

	def ack(self, ids, at: datetime):
		return self._coll.update_many({"_id": {"$in": ids}, "doneAt": None}, {"$set": {"doneAt": at}}).modified_count


class MongoMemberStore:
	"""Everyone who has signed in to Trackistor, as they were on their last visit."""

	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_members

	def seen(self, sub, fields, at):
		self._coll.update_one(
			{"_id": sub}, {"$set": {**fields, "sub": sub, "lastSeenAt": at}, "$setOnInsert": {"firstSeenAt": at}}, upsert=True
		)

	def page(self, q, role, skip, limit):
		flt: dict = {"role": role} if role else {}
		if q:
			has = {"$regex": re.escape(q), "$options": "i"}
			flt["$or"] = [{"username": has}, {"email": has}, {"name": has}]
		rows = self._coll.find(flt, _NO_ID).sort([("lastSeenAt", -1), ("_id", 1)]).skip(skip).limit(limit)
		return list(rows), self._coll.count_documents(flt)

	def get_by_username(self, username):
		return self._coll.find_one({"username": username}, _NO_ID)

	def names(self, subs):
		rows = self._coll.find({"_id": {"$in": list(subs)}}, {"username": 1, "name": 1})
		return {r["_id"]: r.get("name") or r["username"] for r in rows}

	def count(self, role=None):
		return self._coll.count_documents({"role": role} if role else {})

	def delete(self, sub):
		self._coll.delete_one({"_id": sub})


class MongoMatchReviewStore:
	def __init__(self, db: Database) -> None:
		self._coll = db.trackistor_match_reviews

	def approve(self, listing_id, product_id, by, at):
		self._coll.replace_one(
			{"_id": listing_id}, {"_id": listing_id, "product": product_id, "by": by, "at": at}, upsert=True
		)

	def approved(self):
		return [(r["_id"], r["product"]) for r in self._coll.find({}, {"product": 1})]


class MongoAdminLogStore:
	"""Trackistor's entries in drexapi's audit log. New ones go in through accounts.get_audit_store()."""

	def __init__(self, db: Database) -> None:
		self._coll = db.audit

	def page(self, prefix, skip, limit):
		q = {"action": {"$regex": f"^{re.escape(prefix)}"}}
		rows = self._coll.find(q, _NO_ID).sort("created_at", -1).skip(skip).limit(limit)
		return list(rows), self._coll.count_documents(q)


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


def get_member_store() -> MemberStore:
	return MongoMemberStore(get_db())


def get_match_review_store() -> MatchReviewStore:
	return MongoMatchReviewStore(get_db())


def get_admin_log_store() -> AdminLogStore:
	return MongoAdminLogStore(get_db())
