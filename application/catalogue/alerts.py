"""Alert evaluation, run after each pushed sync."""
from datetime import datetime, timezone
from uuid import UUID, uuid4

from .service import Catalogue
from .pricing import alert_sites, condition_holds, product_state, site_name
from infrastructure.persistence.catalogue import (
	get_alert_store,
	get_catalogue_store,
	get_notification_store,
	get_project_stores_store,
)


def _inr(n: float) -> str:
	return f"₹{n:,.2f}".rstrip("0").rstrip(".")


def _message(type_: str, product_name: str, state: dict, reference_price: float | None) -> str:
	where = f" at {site_name(state['bestSite'])}" if state["bestSite"] else ""
	if type_ == "back_in_stock":
		return f"{product_name} is back in stock{where} for {_inr(state['bestPrice'])}."
	if type_ == "price_below":
		return f"{product_name} dropped to {_inr(state['bestPrice'])}{where}."
	return f"{product_name} fell from {_inr(reference_price)} to {_inr(state['bestPrice'])}{where}."


def evaluate_alerts(app: Catalogue) -> int:
	"""Edge-triggered: an alert fires when its condition turns true and re-arms
	once it turns false, so nobody is notified on every sync. Returns alerts fired."""
	catalogue, notifications = get_catalogue_store(), get_notification_store()
	project_stores = get_project_stores_store()
	fired = 0
	stores_by_project: dict[str, list[str] | None] = {}
	for a in get_alert_store().active():
		pid = a["project_id"]
		if pid not in stores_by_project:
			stores_by_project[pid] = project_stores.sites_for(pid)
		state = product_state(a["product"], alert_sites(a.get("site"), stores_by_project[pid]))
		holds = condition_holds(a["type"], state, a.get("threshold"), a.get("reference_price"))

		if holds and not a["condition_met"]:
			product = catalogue.product(a["product"])
			if not product:
				continue
			notifications.add({
				"id": uuid4().hex,
				"user_id": a["user_id"],
				"project_id": pid,
				"alert_id": a["id"],
				"product": a["product"],
				"message": _message(a["type"], product["name"], state, a.get("reference_price")),
				"read": False,
				"createdAt": datetime.now(timezone.utc),
			})
			app.fire_alert(UUID(a["id"]), state["bestPrice"])
			fired += 1
		elif not holds and a["condition_met"]:
			app.rearm_alert(UUID(a["id"]))
	return fired
