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

from .alerts import evaluate_alerts
from .service import Catalogue
from infrastructure.persistence.catalogue import (
	get_alert_store,
	get_bom_store,
	get_catalogue_store,
	get_search_term_store,
	get_task_store,
)

MAX_POPULAR_TERMS = 60
MAX_WATCHED_TERMS = 200


def _now() -> datetime:
	return datetime.now(timezone.utc)


def apply_batch(app: Catalogue, *, products: list[dict], listings: list[dict],
				price_points: list[dict], tombstones: list[dict]) -> dict:
	store = get_catalogue_store()
	if products:
		store.upsert_products(products)
	if listings:
		store.upsert_listings(listings)
	if price_points:
		store.add_price_points(price_points)
	remapped = 0
	for t in tombstones:
		store.delete_product(t["productId"])
		if t.get("into") and t["into"] != t["productId"]:
			remapped += app.remap_product(t["productId"], t["into"])
	return {
		"products": len(products), "listings": len(listings), "pricePoints": len(price_points),
		"tombstones": len(tombstones), "remapped": remapped,
	}


def record_run(app: Catalogue, run: dict, meta: dict | None) -> dict:
	store = get_catalogue_store()
	if meta is not None:
		store.set_meta(meta)
	alerts_fired = 0
	if run["status"] != "running":
		alerts_fired = evaluate_alerts(app)
		run = {**run, "alertsFired": alerts_fired}
	store.upsert_run(run)
	return {"alertsFired": alerts_fired}


# --- search terms + task queue ---

def record_search(term: str) -> None:
	t = " ".join(term.strip().lower().split())
	if not 2 <= len(t) <= 60:
		return
	get_search_term_store().record(t, _now())


def terms_to_sync() -> list[str]:
	"""Popular user searches + part numbers of everything someone watches or builds with.
	The scraper adds its own seed list."""
	popular = get_search_term_store().popular(_now() - timedelta(days=30), MAX_POPULAR_TERMS)
	watched_ids = get_alert_store().active_product_ids() | get_bom_store().product_ids()
	watched = []
	for p in get_catalogue_store().products(list(watched_ids), MAX_WATCHED_TERMS):
		tokens = p.get("partTokens") or []
		watched.append(" ".join(tokens[:2]) if tokens else " ".join(p["name"].split()[:4]))
	seen: dict[str, None] = {}
	for t in [*watched, *popular]:
		seen.setdefault(t.lower(), None)
	return list(seen)


def queue_task(kind: str, requested_by: str, **fields) -> dict:
	"""Admin requests the scraper picks up on its next poll. A pending task of the same kind/target is reused."""
	tasks = get_task_store()
	existing = tasks.find_pending(kind, fields)
	if existing:
		return existing
	doc = {"id": uuid4().hex, "kind": kind, **fields, "requestedBy": requested_by, "createdAt": _now(), "doneAt": None}
	tasks.add(doc)
	return doc


def pending_tasks() -> list[dict]:
	return get_task_store().pending()


def ack_tasks(ids: list[str]) -> int:
	return get_task_store().ack(ids, _now())
