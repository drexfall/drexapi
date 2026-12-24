"""The admin panel's reads and writes: what needs a look, checks, and offers grouped with the wrong part."""

from datetime import datetime, timedelta, timezone

from infrastructure.persistence.trackistor import (
	get_bom_store,
	get_match_review_store,
	get_member_store,
	get_search_term_store,
	get_task_store,
	get_trackistor_store,
)

from . import admin_log, queries
from .ingest import pending_tasks, queue_task

# The matcher groups offers that score 0.6 or more; most mistakes on live data sit under this.
UNSURE_BELOW = 0.75
PAGE_SIZE = 20
CHECKS_SHOWN = 30


class NotFound(Exception):
	pass


class Refused(Exception):
	pass


def _settled() -> list[tuple[str, str]]:
	"""Uncertain offers nobody has to look at: kept by an admin, or about to be split off."""
	listings = get_trackistor_store().listings([t["listingId"] for t in pending_tasks() if t["kind"] == "detach"])
	return [*get_match_review_store().approved(), *((x["id"], x["product"]) for x in listings)]


def waiting() -> dict:
	"""What an admin should look at. The panel's menu shows these counts."""
	_, matches = get_trackistor_store().uncertain_listings(UNSURE_BELOW, _settled(), 0, 1)
	failing = [s for s in queries.sites() if s["enabled"] and s["lastResult"] and not s["lastResult"]["ok"]]
	return {"matches": matches, "stores": len(failing), "tasks": len(pending_tasks())}


def overview() -> dict:
	store, members = get_trackistor_store(), get_member_store()
	runs = [r for r in store.runs(CHECKS_SHOWN) if r["status"] != "running"]
	return {
		"counts": {
			"parts": store.product_count(), "offers": store.listing_count(),
			"members": members.count(), "admins": members.count("admin"), "lists": get_bom_store().count(),
		},
		"status": queries.status(),
		"checks": [
			{
				"startedAt": r["startedAt"], "ok": r["status"] == "done" and all(s["ok"] for s in r["sites"]),
				"seen": sum(s["listingsSeen"] for s in r["sites"]),
				"created": sum(s["listingsCreated"] for s in r["sites"]),
				"priceChanges": sum(s["priceChanges"] for s in r["sites"]),
			}
			for r in reversed(runs)
		],
		"searches": [
			{"term": t["term"], "count": t["count"]}
			for t in get_search_term_store().top(datetime.now(timezone.utc) - timedelta(days=30), 10)
		],
	}


# --- checks: the scraper runs on a local machine, so requests wait for its next poll ---


def tasks() -> list[dict]:
	rows = pending_tasks()
	titles = {x["id"]: x["title"] for x in get_trackistor_store().listings([r["listingId"] for r in rows if r.get("listingId")])}
	names = get_member_store().names({r["requestedBy"] for r in rows})
	return [
		{
			"id": r["id"], "kind": r["kind"], "createdAt": r["createdAt"], "by": names.get(r["requestedBy"]),
			"label": titles.get(r.get("listingId"), ""),
		}
		for r in rows
	]


def request_check(actor: str) -> None:
	if queue_task("sync", actor):
		admin_log.record(actor, "check_requested")


def cancel_task(actor: str, task_id: str) -> None:
	task = get_task_store().cancel(task_id)
	if not task:
		raise NotFound("That request has already been picked up.")
	listing = get_trackistor_store().listing(task["listingId"]) if task.get("listingId") else None
	admin_log.record(actor, "request_cancelled", task["kind"], task_id, listing["title"] if listing else "")


# --- matches ---


def matches(page: int) -> dict:
	"""Offers the matcher wasn't sure about, least certain first, each with the part it was put on."""
	store = get_trackistor_store()
	rows, total = store.uncertain_listings(UNSURE_BELOW, _settled(), (page - 1) * PAGE_SIZE, PAGE_SIZE)
	products = {p["id"]: p for p in store.products([r["product"] for r in rows])}
	return {
		"items": [
			{
				"offer": {k: r.get(k) for k in ("id", "site", "title", "url", "image", "price", "inStock", "matchScore")},
				"part": queries.card(products[r["product"]]),
			}
			for r in rows if r["product"] in products
		],
		"total": total, "page": page, "pageSize": PAGE_SIZE,
	}


def _listing(listing_id: str) -> dict:
	listing = get_trackistor_store().listing(listing_id)
	if not listing:
		raise NotFound("No offer with that id.")
	return listing


def keep_match(actor: str, listing_id: str) -> None:
	listing = _listing(listing_id)
	get_match_review_store().approve(listing_id, listing["product"], actor, datetime.now(timezone.utc))
	admin_log.record(actor, "match_kept", "listing", listing_id, listing["title"])


def split_off(actor: str, listing_id: str) -> None:
	"""Give a wrongly grouped offer its own part, on the scraper's next poll."""
	listing = _listing(listing_id)
	if len(get_trackistor_store().listings_for(listing["product"])) < 2:
		raise Refused("This is the only offer on its part, so there is nothing to split.")
	if queue_task("detach", actor, listingId=listing_id):
		admin_log.record(actor, "split_requested", "listing", listing_id, listing["title"])
