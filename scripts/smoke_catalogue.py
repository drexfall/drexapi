"""Smoke test for the catalogue: ingest -> search -> BOMs -> alerts -> regrouping -> tasks.

Needs a local Mongo (catalogue search uses text indexes). Uses a throwaway
database and drops it afterwards; never touches MONGODB_URI from .env.

Run: PYTHONPATH=. .venv/bin/python scripts/smoke_catalogue.py [mongodb://127.0.0.1:27017]
"""
import os
import sys

# process env beats .env: in-memory event store, no cluster for the other modules
os.environ.update(
	PERSISTENCE_MODULE="eventsourcing.sqlite", SQLITE_DBNAME=":memory:", MONGODB_URI="",
	CATALOGUE_INGEST_TOKEN="smoke-token",
)

from fastapi.testclient import TestClient  # noqa: E402
from pymongo import MongoClient  # noqa: E402

from es.catalogue.store import set_db  # noqa: E402
from es.domain import EDITOR, VIEWER  # noqa: E402
from es.readmodel import InMemoryReadModelStore, set_read_store  # noqa: E402
from es.system import get_projects_app  # noqa: E402
from fastapp.auth import Principal, require_principal  # noqa: E402
from fastapp.main import app  # noqa: E402

DB = "drexapi_catalogue_smoke"
INGEST = {"authorization": "Bearer smoke-token"}
A, B, C = "a" * 24, "b" * 24, "c" * 24
LA1, LA2, LB1, LC1 = "1" * 24, "2" * 24, "3" * 24, "4" * 24
T0 = "2026-01-01T00:00:00.000Z"


def product(pid, slug, name, tokens, best, sites):
	return {
		"id": pid, "slug": slug, "name": name, "category": "microcontrollers", "partTokens": tokens,
		"tokens": tokens, "aliases": [name],
		"stats": {"bestPrice": best, "bestSite": "alpha", "inStockCount": sites, "listingCount": sites, "siteCount": sites},
	}


def listing(lid, pid, site, price, in_stock=True, info_score=0):
	return {
		"id": lid, "product": pid, "site": site, "externalId": lid[:4], "url": f"https://{site}.example/{lid[:4]}",
		"title": f"{site} part {lid[:4]}", "price": price, "inStock": in_stock, "lastSeenAt": T0,
		"infoScore": info_score, "info": {"sections": [], "specs": [{"name": "V", "value": "5"}], "docs": []} if info_score else None,
	}


def run(rid, status, **extra):
	return {"id": rid, "trigger": "cli", "status": status, "startedAt": T0, **extra}


def main() -> None:
	uri = sys.argv[1] if len(sys.argv) > 1 else "mongodb://127.0.0.1:27017"
	client = MongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=3000)
	client.drop_database(DB)
	set_db(client[DB])
	set_read_store(InMemoryReadModelStore())

	who = {"sub": "auth0|owner", "admin": False}
	app.dependency_overrides[require_principal] = lambda: Principal(
		sub=who["sub"], email="", email_verified=True, raw={}, is_admin=who["admin"]
	)
	c = TestClient(app)

	def as_(sub, admin=False):
		who.update(sub=sub, admin=admin)
		return c

	try:
		# --- ingest ---
		assert c.post("/ingest/catalogue/runs", json=run("9" * 24, "running")).status_code == 401
		meta = {
			"sites": [
				{"key": "alpha", "name": "Alpha", "baseUrl": "https://alpha.example", "platform": "shopify", "strategy": "catalog", "band": "red", "enabled": True},
				{"key": "beta", "name": "Beta", "baseUrl": "https://beta.example", "platform": "zencart", "strategy": "search", "band": "blue", "enabled": True},
			],
			"categories": [{"slug": "microcontrollers", "name": "Microcontrollers"}],
		}
		r = c.post("/ingest/catalogue/runs", headers=INGEST, json=run("9" * 24, "running", meta=meta))
		assert r.status_code == 200, r.text
		r = c.post("/ingest/catalogue/batch", headers=INGEST, json={
			"products": [
				product(A, "esp32-devkit", "ESP32 DevKit V1", ["esp32"], 450, 2),
				product(B, "hc-sr04", "HC-SR04 Ultrasonic Sensor", ["hcsr04"], 60, 1),
				product(C, "nema17", "NEMA17 Stepper", ["nema17"], None, 0),
			],
			"listings": [
				listing(LA1, A, "alpha", 450, info_score=3), listing(LA2, A, "beta", 500),
				listing(LB1, B, "beta", 60), listing(LC1, C, "alpha", 900, in_stock=False),
			],
			"pricePoints": [
				{"id": "5" * 24, "listing": LA1, "site": "alpha", "price": 480, "inStock": True, "at": "2025-06-01T00:00:00Z"},
				{"id": "6" * 24, "listing": LA1, "site": "alpha", "price": 450, "inStock": True, "at": T0},
			],
		})
		assert r.status_code == 200, r.text
		assert r.json()["listings"] == 4
		# resending is harmless
		assert c.post("/ingest/catalogue/batch", headers=INGEST, json={"pricePoints": [
			{"id": "6" * 24, "listing": LA1, "site": "alpha", "price": 450, "inStock": True, "at": T0},
		]}).status_code == 200

		# --- public catalogue ---
		assert c.get("/catalogue/status").json()["running"] is True
		assert [s["listingCount"] for s in c.get("/catalogue/sites").json()] == [2, 2]
		assert c.get("/catalogue/categories").json()[0]["productCount"] == 3
		assert [p["id"] for p in c.get("/catalogue/products?q=esp32").json()["items"]] == [A]
		assert [p["id"] for p in c.get("/catalogue/products?q=HC-SR04").json()["items"]] == [B]
		assert [p["id"] for p in c.get("/catalogue/products?q=esp3").json()["items"]] == [A], "substring fallback"
		assert [p["id"] for p in c.get("/catalogue/products/suggest?q=hc sr04").json()] == [B]
		assert c.get("/catalogue/products?inStock=1").json()["total"] == 2
		assert [p["id"] for p in c.get("/catalogue/products?sort=price").json()["items"]] == [B, A]
		d = c.get("/catalogue/products/esp32-devkit").json()
		assert d["info"]["site"] == "alpha" and [x["price"] for x in d["listings"]] == [450, 500]
		h = c.get("/catalogue/products/esp32-devkit/history?days=0").json()
		assert len(next(s for s in h["series"] if s["listingId"] == LA1)["points"]) == 2
		assert c.get("/catalogue/products/nope").status_code == 404

		# --- project, stores, BOM ---
		projects = get_projects_app()
		puuid = projects.create(owner_id="auth0|owner", name="Robot")
		pid = str(puuid)
		projects.add_member(puuid, "auth0|editor", EDITOR)
		projects.add_member(puuid, "auth0|viewer", VIEWER)
		base = f"/projects/{pid}"

		assert as_("auth0|viewer").put(f"{base}/stores", json={"sites": ["alpha"]}).status_code == 403
		assert as_("auth0|editor").put(f"{base}/stores", json={"sites": ["nope"]}).status_code == 400
		assert as_("auth0|editor").get(f"{base}/stores").json() == {"sites": None}

		r = as_("auth0|editor").post(f"{base}/boms", json={"name": "Rover", "items": [{"product": A, "qty": 2}]})
		assert r.status_code == 201, r.text
		bid = r.json()["id"]
		assert as_("auth0|viewer").post(f"{base}/boms", json={"name": "X"}).status_code == 403
		assert as_("auth0|editor").post(f"{base}/boms/{bid}/items", json={"product": B, "qty": 4}).status_code == 201
		assert as_("auth0|editor").post(f"{base}/boms/{bid}/items", json={"product": B, "qty": 1}).status_code == 201
		bom = as_("auth0|viewer").get(f"{base}/boms/{bid}").json()
		assert bom["summary"]["cheapestTotal"] == 2 * 450 + 5 * 60, bom["summary"]
		assert [line["qty"] for line in bom["lines"]] == [2, 5]
		assert bom["summary"]["perSite"][0] == {"site": "beta", "total": 2 * 500 + 5 * 60, "covered": 2}
		# limiting the project to alpha drops beta's offers
		as_("auth0|editor").put(f"{base}/stores", json={"sites": ["alpha"]})
		bom = as_("auth0|viewer").get(f"{base}/boms/{bid}").json()
		assert bom["summary"]["unavailable"] == 1 and bom["summary"]["cheapestTotal"] == 900
		as_("auth0|editor").put(f"{base}/stores", json={"sites": None})
		csv = as_("auth0|viewer").get(f"{base}/boms/{bid}/export.csv")
		assert csv.status_code == 200 and "ESP32 DevKit V1" in csv.text
		# same as the rest of /projects/{pid}: non-members get 403
		assert as_("auth0|stranger").get(f"{base}/boms").status_code == 403

		# --- alerts: edge-triggered on the next pushed run ---
		r = as_("auth0|viewer").post(f"{base}/alerts", json={"product": A, "type": "price_below", "threshold": 400})
		assert r.status_code == 201 and r.json()["conditionMet"] is False, r.text
		aid = r.json()["id"]
		r = as_("auth0|viewer").post(f"{base}/alerts", json={"product": B, "type": "back_in_stock"})
		assert r.json()["conditionMet"] is True, "in stock now: must not alert about the present"
		assert as_("auth0|viewer").post(f"{base}/alerts", json={"product": C, "type": "price_drop", "threshold": 10}).status_code == 400
		assert len(as_("auth0|editor").get(f"{base}/alerts").json()) == 0, "alerts are personal"

		c.post("/ingest/catalogue/batch", headers=INGEST, json={"listings": [listing(LA1, A, "alpha", 380, info_score=3)]})
		r = c.post("/ingest/catalogue/runs", headers=INGEST, json=run("9" * 24, "done", finishedAt=T0))
		assert r.json() == {"alertsFired": 1}, r.text
		n = as_("auth0|viewer").get("/catalogue/notifications").json()
		assert n["unread"] == 1 and "dropped to ₹380" in n["items"][0]["message"], n
		assert n["items"][0]["product"]["slug"] == "esp32-devkit"
		# still below: no second notification
		assert c.post("/ingest/catalogue/runs", headers=INGEST, json=run("8" * 24, "done")).json() == {"alertsFired": 0}
		as_("auth0|viewer").post("/catalogue/notifications/read-all")
		assert as_("auth0|viewer").get("/catalogue/notifications").json()["unread"] == 0
		assert as_("auth0|editor").patch(f"{base}/alerts/{aid}", json={"active": False}).status_code == 404
		assert as_("auth0|viewer").patch(f"{base}/alerts/{aid}", json={"active": False}).status_code == 200

		# --- regrouping: B merged into A ---
		r = c.post("/ingest/catalogue/batch", headers=INGEST, json={
			"listings": [listing(LB1, A, "beta", 60)],
			"tombstones": [{"productId": B, "into": A, "at": T0}],
		})
		assert r.json()["remapped"] == 2, r.text  # one BOM, one alert
		bom = as_("auth0|viewer").get(f"{base}/boms/{bid}").json()
		assert [(line["product"]["id"], line["qty"]) for line in bom["lines"]] == [(A, 7)], bom["lines"]
		alerts = as_("auth0|viewer").get(f"{base}/alerts").json()
		assert {a["product"]["_id"] for a in alerts} == {A}
		assert c.get("/catalogue/products/hc-sr04").status_code == 404

		# --- admin tasks for the scraper ---
		assert as_("auth0|viewer").post("/catalogue/admin/sync").status_code == 403
		t1 = as_("auth0|root", admin=True).post("/catalogue/admin/sync").json()
		assert as_("auth0|root", admin=True).post("/catalogue/admin/sync").json()["id"] == t1["id"], "deduped"
		assert as_("auth0|root", admin=True).post(f"/catalogue/admin/listings/{LA2}/detach").status_code == 202
		assert as_("auth0|root", admin=True).post(f"/catalogue/admin/listings/{'0' * 24}/detach").status_code == 404
		t = c.get("/ingest/catalogue/tasks", headers=INGEST).json()
		assert [x["kind"] for x in t["tasks"]] == ["sync", "detach"]
		assert "esp32" in t["terms"], t["terms"]
		assert c.post("/ingest/catalogue/tasks/ack", headers=INGEST, json={"ids": [x["id"] for x in t["tasks"]]}).json() == {"acked": 2}
		assert c.get("/ingest/catalogue/tasks", headers=INGEST).json()["tasks"] == []
		assert len(as_("auth0|root", admin=True).get("/catalogue/admin/sync-runs").json()) == 2

		# --- delete ---
		assert as_("auth0|editor").delete(f"{base}/boms/{bid}").status_code == 204
		assert as_("auth0|editor").get(f"{base}/boms").json() == []
		print("OK — catalogue ingest, search, BOMs, alerts, regrouping, tasks")
	finally:
		client.drop_database(DB)


if __name__ == "__main__":
	main()
