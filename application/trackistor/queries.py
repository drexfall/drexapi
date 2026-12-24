from datetime import datetime, timedelta, timezone

from infrastructure.persistence.trackistor import get_trackistor_store

PAGE_SIZE = 24


_STATS = {"bestPrice": None, "bestSite": None, "maxPrice": None, "inStockCount": 0, "listingCount": 0, "siteCount": 0}


def card(p: dict) -> dict:
	card = {k: p.get(k) for k in ("id", "slug", "name", "category", "image", "brand")}
	return {**card, "attrs": p.get("attrs") or {}, "stats": {**_STATS, **(p.get("stats") or {})}}


def _with_offers(products: list[dict]) -> list[dict]:
	"""Cards with each store's best offer, what you can buy first and the cheapest of it on top."""
	offers: dict[str, dict[str, dict]] = {}
	listings = get_trackistor_store().listings_for_products([p["id"] for p in products], None)
	for x in sorted(listings, key=lambda x: (not x["inStock"], x["price"])):
		offers.setdefault(x["product"], {}).setdefault(x["site"], {k: x[k] for k in ("site", "price", "inStock")})
	return [{**card(p), "offers": list(offers.get(p["id"], {}).values())} for p in products]


def search_products(*, q: str, category: str | None, site: str | None, in_stock: bool, sort: str, page: int) -> dict:
	items, total = get_trackistor_store().search(
		q=q, category=category, site=site, in_stock=in_stock, sort=sort,
		skip=(page - 1) * PAGE_SIZE, limit=PAGE_SIZE,
	)
	return {"items": _with_offers(items), "total": total, "page": page, "pageSize": PAGE_SIZE}


def suggest(q: str) -> list[dict]:
	q = q.strip()
	if len(q) < 2:
		return []
	items, _ = get_trackistor_store().search(
		q=q, category=None, site=None, in_stock=False, sort="relevance", skip=0, limit=8
	)
	return [card(p) for p in items]


def find_product(slug_or_id: str) -> dict | None:
	return get_trackistor_store().product(slug_or_id)


def product_detail(p: dict) -> dict:
	listings = get_trackistor_store().listings_for(p["id"])
	# stores describe the same part differently; show the most detailed description, credited to its store
	described = max((x for x in listings if x.get("infoScore", 0) > 0), key=lambda x: x["infoScore"], default=None)
	return {
		**card(p),
		"info": {**described["info"], "site": described["site"], "url": described["url"]} if described else None,
		"partTokens": p.get("partTokens") or [],
		"aliases": p.get("aliases") or [],
		"locked": bool(p.get("locked")),
		"listings": [
			{k: x.get(k) for k in (
				"id", "site", "title", "url", "price", "mrp", "inStock", "sku", "matchScore", "matchMethod", "lastSeenAt",
			)}
			for x in listings
		],
	}


def history(p: dict, days: int) -> dict:
	"""Price history grouped by listing. days=0 means everything."""
	store = get_trackistor_store()
	listings = store.listings_for(p["id"])
	start = datetime.now(timezone.utc) - timedelta(days=days) if days else None
	series = []
	for lst in listings:
		points = store.price_points(lst["id"], start, 5000)
		if start:
			# the last point before the window, so lines begin at the left edge instead of mid-chart
			prior = store.price_point_before(lst["id"], start)
			if prior:
				points.insert(0, {**prior, "at": start})
		series.append({
			"listingId": lst["id"],
			"site": lst["site"],
			"title": lst["title"],
			"points": [{"t": pt["at"], "price": pt["price"], "inStock": pt["inStock"]} for pt in points],
			"current": {"price": lst["price"], "inStock": lst["inStock"]},
		})
	return {"days": days, "series": series}


def _public_result(r: dict | None, with_errors: bool) -> dict | None:
	if r is None or with_errors:
		return r
	return {**r, "errors": []}


def sites(*, with_errors: bool = False) -> list[dict]:
	store = get_trackistor_store()
	meta = store.meta()
	# a run can cover only some stores (`sync quartz`), so take each store's own latest result
	last: dict[str, dict] = {}
	for run in store.finished_runs(50):
		for r in run.get("sites", []):
			last.setdefault(r["site"], r)
	counts = store.listing_counts_by_site()
	return [
		{
			**{k: s.get(k) for k in ("key", "name", "baseUrl", "band", "enabled", "platform")},
			"listingCount": counts.get(s["key"], 0),
			"lastResult": _public_result(last.get(s["key"]), with_errors),
		}
		for s in meta["sites"]
	]


def categories() -> list[dict]:
	store = get_trackistor_store()
	meta = store.meta()
	counts = store.product_counts_by_category()
	return [{"slug": c["slug"], "name": c["name"], "productCount": counts.get(c["slug"], 0)} for c in meta["categories"]]


def status() -> dict:
	store = get_trackistor_store()
	last = store.latest_run()
	return {
		"running": bool(last and last["status"] == "running"),
		"lastRun": {k: last.get(k) for k in ("startedAt", "finishedAt", "status")} if last else None,
		# the scraper runs on someone's machine, so this is its own estimate
		"nextRunAt": last.get("nextRunAt") if last else None,
		"productCount": store.product_count(),
		"listingCount": store.listing_count(),
	}


def sync_runs(limit: int = 30) -> list[dict]:
	return get_trackistor_store().runs(limit)
