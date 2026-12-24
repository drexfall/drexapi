from uuid import NAMESPACE_URL, uuid5

from eventsourcing.domain import Aggregate, event

ALERT_TYPES = ("price_below", "price_drop", "back_in_stock")


class Bom(Aggregate):
	"""A list of parts to buy. The app calls it a list and shows it to `created_by`; ones made in a
	drexapi project also carry its id."""

	@event("Created")
	def __init__(self, project_id: str, created_by: str, name: str, description: str, items: list):
		self.project_id = project_id
		self.created_by = created_by
		self.name = name
		self.description = description
		# [{id, product, qty, note}]
		self.items = items
		self.deleted = False

	@event("Updated")
	def update(self, name: str, description: str, items: list) -> None:
		self.name = name
		self.description = description
		self.items = items

	@event("ItemAdded")
	def add_item(self, item_id: str, product: str, qty: int, note: str | None) -> None:
		# adding a part that's already on the BOM raises its quantity
		for item in self.items:
			if item["product"] == product:
				self.items = [
					{**i, "qty": i["qty"] + qty} if i["product"] == product else i for i in self.items
				]
				return
		self.items = [*self.items, {"id": item_id, "product": product, "qty": qty, "note": note}]

	@event("Renamed")
	def rename(self, name: str, description: str) -> None:
		self.name = name
		self.description = description

	@event("ItemChanged")
	def change_item(self, item_id: str, qty: int, note: str | None) -> None:
		self.items = [{**i, "qty": qty, "note": note} if i["id"] == item_id else i for i in self.items]

	@event("ItemRemoved")
	def remove_item(self, item_id: str) -> None:
		self.items = [i for i in self.items if i["id"] != item_id]

	@event("ProductRemapped")
	def remap_product(self, from_id: str, to_id: str) -> None:
		# two lines can land on the same part; merge them
		merged: list[dict] = []
		for item in self.items:
			item = {**item, "product": to_id} if item["product"] == from_id else item
			same = next((m for m in merged if m["product"] == item["product"]), None)
			if same:
				same["qty"] += item["qty"]
			else:
				merged.append(dict(item))
		self.items = merged

	@event("Deleted")
	def delete(self) -> None:
		self.deleted = True


class Alert(Aggregate):
	"""Edge-triggered: fires when its condition turns true, re-arms once it is false again.

	price_below:   best in-stock price <= threshold (INR)
	price_drop:    best in-stock price fell by >= threshold percent since created / last fired
	back_in_stock: at least one store (or the chosen store) has it in stock
	"""

	@event("Created")
	def __init__(
		self,
		project_id: str,
		user_id: str,
		product: str,
		type: str,
		threshold: float | None,
		site: str | None,
		reference_price: float | None,
		condition_met: bool,
	):
		self.project_id = project_id
		self.user_id = user_id
		self.product = product
		self.type = type
		self.threshold = threshold
		self.site = site
		self.reference_price = reference_price
		# start armed only if the condition is false now, so nobody is alerted about the present
		self.condition_met = condition_met
		self.active = True
		self.last_triggered_at: str | None = None
		self.deleted = False

	@event("Updated")
	def update(self, changes: dict) -> None:
		for key in ("active", "threshold"):
			if changes.get(key) is not None:
				setattr(self, key, changes[key])

	@event("Fired")
	def fire(self, at: str, best_price: float | None) -> None:
		self.condition_met = True
		self.last_triggered_at = at
		# price drops are relative: measure the next drop from here
		if self.type == "price_drop":
			self.reference_price = best_price

	@event("Rearmed")
	def rearm(self) -> None:
		self.condition_met = False

	@event("ProductRemapped")
	def remap_product(self, to_id: str) -> None:
		self.product = to_id

	@event("Deleted")
	def delete(self) -> None:
		self.deleted = True


class ProjectStores(Aggregate):
	"""Which stores a project buys from. `sites=None` means every store."""

	@staticmethod
	def create_id(project_id: str):
		return uuid5(NAMESPACE_URL, f"/catalogue/project-stores/{project_id}")

	@event("Created")
	def __init__(self, project_id: str, sites: list | None):
		self.project_id = project_id
		self.sites = sites

	@event("Set")
	def set_sites(self, sites: list | None) -> None:
		self.sites = sites
