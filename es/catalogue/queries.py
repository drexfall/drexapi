"""Read queries behind the public catalogue API (search, product page, history)."""
import re
from datetime import datetime, timedelta, timezone

from .store import get_db

PAGE_SIZE = 24
_WORD = re.compile(r"[a-z0-9]+")


def _card(p: dict) -> dict:
	return {k: p.get(k) for k in ("id", "slug", "name", "category", "image", "brand", "stats")}


def _search_words(q: str) -> str:
	"""Words for the text index. Part numbers are indexed without separators
	("hcsr04"), so "HC-SR04" and "hc sr04" also try the joined form."""
	words = _WORD.findall(q.lower())
	if 1 < len(words) <= 4:
		words.append("".join(words))
	return " ".join(words)


def _compact(q: str) -> str:
	return "".join(_WORD.findall(q.lower()))


def search_products(*, q: str, category: str | None, site: str | None, in_stock: bool, sort: str, page: int) -> dict:
	db = get_db()
	coll = db.catalogue_products
	flt: dict = {}
	if category:
		flt["category"] = category
	if in_stock:
		flt["stats.inStockCount"] = {"$gt": 0}
	if site:
		flt["_id"] = {"$in": db.catalogue_listings.distinct("product", {"site": site})}
	if sort == "price":
		flt["stats.bestPrice"] = {"$ne": None}

	popular = [("stats.siteCount", -1), ("stats.inStockCount", -1), ("stats.listingCount", -1)]
	skip = (page - 1) * PAGE_SIZE

	def run(f: dict, order, projection=None):
		cur = coll.find(f, {"_id": 0, **(projection or {})})
		return list(cur.sort(order).skip(skip).limit(PAGE_SIZE)), coll.count_documents(f)

	if not q:
		items, total = run(flt, [("stats.bestPrice", 1)] if sort == "price" else popular)
	else:
		tf = {**flt, "$text": {"$search": _search_words(q)}}
		if sort == "price":
			items, total = run(tf, [("stats.bestPrice", 1)])
		elif sort == "relevance":
			items, total = run(tf, [("score", {"$meta": "textScore"})], {"score": {"$meta": "textScore"}})
		else:
			items, total = run(tf, popular)
		# the text index needs whole words; fall back to substring search for partial input like "esp3"
		if total == 0:
			rx = {"$regex": re.escape(q), "$options": "i"}
			items, total = run(
				{**flt, "$or": [{"name": rx}, {"aliases": rx}]},
				[("stats.bestPrice", 1)] if sort == "price" else [("stats.siteCount", -1)],
			)
	return {"items": [_card(p) for p in items], "total": total, "page": page, "pageSize": PAGE_SIZE}


def suggest(q: str) -> list[dict]:
	q = q.strip()[:60]
	if len(q) < 2:
		return []
	ors: list[dict] = [{"name": {"$regex": re.escape(q), "$options": "i"}}]
	compact = _compact(q)
	if compact:
		ors.append({"partTokens": compact})
	cur = get_db().catalogue_products.find({"$or": ors}, {"_id": 0}).sort("stats.siteCount", -1).limit(8)
	return [_card(p) for p in cur]


def find_product(slug_or_id: str) -> dict | None:
	coll = get_db().catalogue_products
	return coll.find_one({"slug": slug_or_id}, {"_id": 0}) or coll.find_one({"_id": slug_or_id}, {"_id": 0})


def product_detail(p: dict) -> dict:
	listings = list(
		get_db().catalogue_listings.find({"product": p["id"]}, {"_id": 0}).sort([("inStock", -1), ("price", 1)])
	)
	# stores describe the same part differently; show the most detailed description, credited to its store
	described = max((x for x in listings if x.get("infoScore", 0) > 0), key=lambda x: x["infoScore"], default=None)
	return {
		**_card(p),
		"info": {**described["info"], "site": described["site"], "url": described["url"]} if described else None,
		"attrs": p.get("attrs") or {},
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
	db = get_db()
	listings = list(db.catalogue_listings.find({"product": p["id"]}, {"id": 1, "site": 1, "price": 1, "inStock": 1, "title": 1}))
	start = datetime.now(timezone.utc) - timedelta(days=days) if days else None
	series = []
	for lst in listings:
		q: dict = {"listing": lst["id"]}
		if start:
			q["at"] = {"$gte": start}
		points = list(db.catalogue_price_points.find(q, {"_id": 0, "price": 1, "inStock": 1, "at": 1}).sort("at", 1).limit(5000))
		if start:
			# the last point before the window, so lines begin at the left edge instead of mid-chart
			prior = db.catalogue_price_points.find_one(
				{"listing": lst["id"], "at": {"$lt": start}}, {"_id": 0, "price": 1, "inStock": 1}, sort=[("at", -1)]
			)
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


def sites() -> list[dict]:
	db = get_db()
	meta = db.catalogue_meta.find_one({"_id": "meta"}) or {"sites": []}
	# a run can cover only some stores (`sync quartz`), so take each store's own latest result
	last: dict[str, dict] = {}
	for run in db.catalogue_runs.find({"status": {"$ne": "running"}}, {"sites": 1}).sort("startedAt", -1).limit(50):
		for r in run.get("sites", []):
			last.setdefault(r["site"], r)
	counts = {r["_id"]: r["n"] for r in db.catalogue_listings.aggregate([{"$group": {"_id": "$site", "n": {"$sum": 1}}}])}
	return [
		{
			**{k: s.get(k) for k in ("key", "name", "baseUrl", "band", "enabled", "platform")},
			"listingCount": counts.get(s["key"], 0),
			"lastResult": last.get(s["key"]),
		}
		for s in meta["sites"]
	]


def categories() -> list[dict]:
	db = get_db()
	meta = db.catalogue_meta.find_one({"_id": "meta"}) or {"categories": []}
	counts = {r["_id"]: r["n"] for r in db.catalogue_products.aggregate([{"$group": {"_id": "$category", "n": {"$sum": 1}}}])}
	return [{"slug": c["slug"], "name": c["name"], "productCount": counts.get(c["slug"], 0)} for c in meta["categories"]]


def status() -> dict:
	db = get_db()
	last = db.catalogue_runs.find_one(sort=[("startedAt", -1)])
	return {
		"running": bool(last and last["status"] == "running"),
		"lastRun": {k: last.get(k) for k in ("startedAt", "finishedAt", "status")} if last else None,
		# the scraper runs on someone's machine, so this is its own estimate
		"nextRunAt": last.get("nextRunAt") if last else None,
		"productCount": db.catalogue_products.estimated_document_count(),
		"listingCount": db.catalogue_listings.estimated_document_count(),
	}


def sync_runs(limit: int = 30) -> list[dict]:
	return list(get_db().catalogue_runs.find({}, {"_id": 0}).sort("startedAt", -1).limit(limit))
