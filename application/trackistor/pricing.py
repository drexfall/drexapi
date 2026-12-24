from infrastructure.persistence.trackistor import get_trackistor_store


def site_names() -> dict[str, str]:
	return {s["key"]: s["name"] for s in get_trackistor_store().meta()["sites"]}


def site_name(key: str) -> str:
	return site_names().get(key, key)


def product_state(product_id: str, sites: list[str] | None = None) -> dict:
	"""Cheapest in-stock offer for a product, optionally limited to some stores."""
	best = get_trackistor_store().best_offer(product_id, sites)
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


def price_boms(boms: list[list[dict]], sites: list[str] | None) -> list[dict]:
	"""Cost lists of parts two ways, reading the catalogue once for all of them:
	 - cheapest mix: every line bought wherever it's cheapest and in stock
	 - per store:    what one order from a single store would cover and cost
	"""
	store = get_trackistor_store()
	ids = list({i["product"] for items in boms for i in items})
	products = {
		p["id"]: {k: p.get(k) for k in ("id", "name", "slug", "image", "category")}
		for p in store.products(ids)
	}
	offers: dict[str, list[dict]] = {}
	for lst in store.listings_for_products(ids, sites):
		offers.setdefault(lst["product"], []).append({k: lst[k] for k in ("site", "price", "inStock", "url")})
	for of_product in offers.values():
		of_product.sort(key=lambda o: (not o["inStock"], o["price"]))
	site_keys = [s["key"] for s in store.meta()["sites"]]
	return [_price(items, products, offers, site_keys) for items in boms]


def price_bom(items: list[dict], sites: list[str] | None) -> dict:
	return price_boms([items], sites)[0]


def _price(items: list[dict], products: dict, offers_by_product: dict, site_keys: list[str]) -> dict:
	lines = []
	for item in items:
		offers = offers_by_product.get(item["product"], [])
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
	for site in site_keys:
		total, covered = 0.0, 0
		for line in lines:
			offer = next((o for o in line["offers"] if o["site"] == site and o["inStock"]), None)
			if offer:
				total += offer["price"] * line["qty"]
				covered += 1
		if covered:
			per_site.append({"site": site, "total": total, "covered": covered})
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
