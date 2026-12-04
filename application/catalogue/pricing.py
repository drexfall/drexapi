"""Price lookups over the pushed listings: current best offer, alert conditions, BOM costing."""
from infrastructure.persistence.catalogue import get_catalogue_store


def site_name(key: str) -> str:
	return next((s["name"] for s in get_catalogue_store().meta()["sites"] if s["key"] == key), key)


def product_state(product_id: str, sites: list[str] | None = None) -> dict:
	"""Cheapest in-stock offer for a product, optionally limited to some stores."""
	best = get_catalogue_store().best_offer(product_id, sites)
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
	store = get_catalogue_store()
	ids = [i["product"] for i in items]
	products = {
		p["id"]: {k: p.get(k) for k in ("id", "name", "slug", "image", "category")}
		for p in store.products(ids)
	}
	offers_by_product: dict[str, list[dict]] = {}
	for lst in store.listings_for_products(ids, sites):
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
	for site in store.meta()["sites"]:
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
