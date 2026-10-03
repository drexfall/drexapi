"""Price lookups over the pushed listings: current best offer, alert conditions, BOM costing."""
from .store import get_db, meta


def product_state(product_id: str, sites: list[str] | None = None) -> dict:
	"""Cheapest in-stock offer for a product, optionally limited to some stores."""
	q: dict = {"product": product_id, "inStock": True}
	if sites is not None:
		q["site"] = {"$in": sites}
	best = get_db().catalogue_listings.find_one(q, {"price": 1, "site": 1}, sort=[("price", 1)])
	return {
		"bestPrice": best["price"] if best else None,
		"bestSite": best["site"] if best else None,
		"inStock": best is not None,
	}


def alert_sites(alert_site: str | None, project_sites: list[str] | None) -> list[str] | None:
	"""An alert on one store watches that store; otherwise the project's stores."""
	return [alert_site] if alert_site else project_sites


def condition_holds(type_: str, state: dict, threshold: float | None, reference_price: float | None) -> bool:
	best = state["bestPrice"]
	if type_ == "back_in_stock":
		return state["inStock"]
	if type_ == "price_below":
		return best is not None and threshold is not None and best <= threshold
	if type_ == "price_drop":
		return (
			best is not None
			and reference_price is not None
			and threshold is not None
			and best <= reference_price * (1 - threshold / 100)
		)
	return False


def price_bom(items: list[dict], sites: list[str] | None) -> dict:
	"""Cost a BOM two ways:
	 - cheapest mix: every line bought wherever it's cheapest and in stock
	 - per store:    what one order from a single store would cover and cost
	"""
	db = get_db()
	ids = [i["product"] for i in items]
	products = {
		p["id"]: p
		for p in db.catalogue_products.find(
			{"_id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1, "slug": 1, "image": 1, "category": 1}
		)
	}
	lq: dict = {"product": {"$in": ids}}
	if sites is not None:
		lq["site"] = {"$in": sites}
	offers_by_product: dict[str, list[dict]] = {}
	for lst in db.catalogue_listings.find(lq, {"product": 1, "site": 1, "price": 1, "inStock": 1, "url": 1}):
		offers_by_product.setdefault(lst["product"], []).append(
			{"site": lst["site"], "price": lst["price"], "inStock": lst["inStock"], "url": lst["url"]}
		)

	lines = []
	for item in items:
		offers = sorted(
			offers_by_product.get(item["product"], []), key=lambda o: (not o["inStock"], o["price"])
		)
		best = next((o for o in offers if o["inStock"]), None)
		lines.append({
			"id": item["id"],
			"product": products.get(item["product"]),
			"qty": item["qty"],
			"note": item.get("note"),
			"best": best,
			"lineTotal": best["price"] * item["qty"] if best else None,
			"offers": offers,
		})

	per_site = []
	for site in meta()["sites"]:
		total, covered = 0.0, 0
		for line in lines:
			offer = next((o for o in line["offers"] if o["site"] == site["key"] and o["inStock"]), None)
			if offer:
				total += offer["price"] * line["qty"]
				covered += 1
		if covered:
			per_site.append({"site": site["key"], "total": total, "covered": covered})
	per_site.sort(key=lambda s: (-s["covered"], s["total"]))

	return {
		"lines": lines,
		"summary": {
			"cheapestTotal": sum(line["lineTotal"] or 0 for line in lines),
			"unavailable": sum(1 for line in lines if not line["best"]),
			"lineCount": len(lines),
			"perSite": per_site,
		},
	}
