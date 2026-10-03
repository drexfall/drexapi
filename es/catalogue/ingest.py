"""Applying what the local scraper pushes, and what it should do next.

Contract (all writes idempotent, so a failed push can simply be resent):

  POST /ingest/catalogue/batch   products / listings / pricePoints upserted by id,
                                 then tombstones: product deleted, and when `into`
                                 is set, BOM lines and alerts move to that product.
  POST /ingest/catalogue/runs    sync run report, upserted by id. `meta` replaces
                                 the store and category lists. A finished run
                                 (status != running) triggers alert evaluation.
  GET  /ingest/catalogue/tasks   search terms worth syncing + queued admin tasks
                                 (sync now, detach listing).
  POST /ingest/catalogue/tasks/ack
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pymongo import ReplaceOne, UpdateOne

from .alerts import evaluate_alerts
from .app import Catalogue
from .store import get_db

MAX_POPULAR_TERMS = 60
MAX_WATCHED_TERMS = 200


def _now() -> datetime:
	return datetime.now(timezone.utc)


def apply_batch(app: Catalogue, *, products: list[dict], listings: list[dict],
				price_points: list[dict], tombstones: list[dict]) -> dict:
	db = get_db()
	if products:
		db.catalogue_products.bulk_write(
			[ReplaceOne({"_id": p["id"]}, {"_id": p["id"], **p}, upsert=True) for p in products], ordered=False
		)
	if listings:
		db.catalogue_listings.bulk_write(
			[ReplaceOne({"_id": lst["id"]}, {"_id": lst["id"], **lst}, upsert=True) for lst in listings], ordered=False
		)
	if price_points:
		db.catalogue_price_points.bulk_write(
			[UpdateOne({"_id": pt["id"]}, {"$setOnInsert": {"_id": pt["id"], **pt}}, upsert=True) for pt in price_points],
			ordered=False,
		)
	remapped = 0
	for t in tombstones:
		db.catalogue_products.delete_one({"_id": t["productId"]})
		if t.get("into") and t["into"] != t["productId"]:
			remapped += app.remap_product(t["productId"], t["into"])
	return {
		"products": len(products), "listings": len(listings), "pricePoints": len(price_points),
		"tombstones": len(tombstones), "remapped": remapped,
	}


def record_run(app: Catalogue, run: dict, meta: dict | None) -> dict:
	db = get_db()
	if meta is not None:
		db.catalogue_meta.replace_one({"_id": "meta"}, {"_id": "meta", **meta}, upsert=True)
	alerts_fired = 0
	if run["status"] != "running":
		alerts_fired = evaluate_alerts(app)
		run = {**run, "alertsFired": alerts_fired}
	db.catalogue_runs.replace_one({"_id": run["id"]}, {"_id": run["id"], **run}, upsert=True)
	return {"alertsFired": alerts_fired}


# --- search terms + task queue ---

def record_search(term: str) -> None:
	t = " ".join(term.strip().lower().split())
	if not 2 <= len(t) <= 60:
		return
	get_db().catalogue_search_terms.update_one(
		{"term": t}, {"$inc": {"count": 1}, "$set": {"lastSearchedAt": _now()}}, upsert=True
	)


def terms_to_sync() -> list[str]:
	"""Popular user searches + part numbers of everything someone watches or builds with.
	The scraper adds its own seed list."""
	db = get_db()
	since = _now() - timedelta(days=30)
	popular = [
		d["term"]
		for d in db.catalogue_search_terms.find({"lastSearchedAt": {"$gte": since}}).sort("count", -1).limit(MAX_POPULAR_TERMS)
	]
	watched_ids = set(db.catalogue_alerts.distinct("product", {"active": True}))
	watched_ids |= set(db.catalogue_boms.distinct("items.product"))
	watched = []
	for p in db.catalogue_products.find(
		{"_id": {"$in": list(watched_ids)}}, {"partTokens": 1, "name": 1}
	).limit(MAX_WATCHED_TERMS):
		tokens = p.get("partTokens") or []
		watched.append(" ".join(tokens[:2]) if tokens else " ".join(p["name"].split()[:4]))
	seen: dict[str, None] = {}
	for t in [*watched, *popular]:
		seen.setdefault(t.lower(), None)
	return list(seen)


def queue_task(kind: str, requested_by: str, **fields) -> dict:
	"""Admin requests the scraper picks up on its next poll. A pending task of the same kind/target is reused."""
	db = get_db()
	existing = db.catalogue_tasks.find_one({"kind": kind, "doneAt": None, **fields}, {"_id": 0})
	if existing:
		return existing
	doc = {"id": uuid4().hex, "kind": kind, **fields, "requestedBy": requested_by, "createdAt": _now(), "doneAt": None}
	db.catalogue_tasks.insert_one({"_id": doc["id"], **doc})
	doc.pop("_id", None)
	return doc


def pending_tasks() -> list[dict]:
	return list(get_db().catalogue_tasks.find({"doneAt": None}, {"_id": 0}).sort("createdAt", 1))


def ack_tasks(ids: list[str]) -> int:
	res = get_db().catalogue_tasks.update_many({"_id": {"$in": ids}, "doneAt": None}, {"$set": {"doneAt": _now()}})
	return res.modified_count
