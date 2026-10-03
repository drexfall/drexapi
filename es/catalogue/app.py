"""Catalogue application (BOM / Alert / ProjectStores commands) + projection + system."""
from datetime import datetime, timezone
from functools import lru_cache
from uuid import UUID, uuid4

from eventsourcing.application import Application
from eventsourcing.dispatch import singledispatchmethod
from eventsourcing.system import ProcessApplication, SingleThreadedRunner, System

from es.application import CommandError, ProjectNotFound
from es.config import get_settings

from .domain import ALERT_TYPES, Alert, Bom, ProjectStores
from .store import get_db


class BomNotFound(ProjectNotFound):
	pass


class AlertNotFound(ProjectNotFound):
	pass


def _items(items: list[dict]) -> list[dict]:
	"""Normalise incoming lines; one line per product, each with a stable id."""
	out: list[dict] = []
	for i in items:
		same = next((o for o in out if o["product"] == i["product"]), None)
		if same:
			same["qty"] += int(i["qty"])
			continue
		out.append({
			"id": i.get("id") or uuid4().hex,
			"product": i["product"],
			"qty": int(i["qty"]),
			"note": i.get("note"),
		})
	return out


class Catalogue(Application):
	# --- BOMs ---

	def create_bom(self, *, project_id: str, created_by: str, name: str, description: str = "", items=()) -> UUID:
		bom = Bom(project_id=project_id, created_by=created_by, name=name, description=description, items=_items(list(items)))
		self.save(bom)
		return bom.id

	def get_bom(self, bid: UUID) -> Bom:
		try:
			bom = self.repository.get(bid)
		except Exception as exc:
			raise BomNotFound(str(bid)) from exc
		if not isinstance(bom, Bom) or bom.deleted:
			raise BomNotFound(str(bid))
		return bom

	def update_bom(self, bid: UUID, *, name: str, description: str, items: list[dict]) -> None:
		bom = self.get_bom(bid)
		bom.update(name, description, _items(items))
		self.save(bom)

	def add_bom_item(self, bid: UUID, *, product: str, qty: int, note: str | None = None) -> None:
		bom = self.get_bom(bid)
		bom.add_item(uuid4().hex, product, qty, note)
		self.save(bom)

	def delete_bom(self, bid: UUID) -> None:
		bom = self.get_bom(bid)
		bom.delete()
		self.save(bom)

	# --- alerts ---

	def create_alert(self, *, project_id: str, user_id: str, product: str, type: str, threshold: float | None,
					 site: str | None, reference_price: float | None, condition_met: bool) -> UUID:
		if type not in ALERT_TYPES:
			raise CommandError(f"unknown alert type: {type}")
		alert = Alert(
			project_id=project_id, user_id=user_id, product=product, type=type, threshold=threshold,
			site=site, reference_price=reference_price, condition_met=condition_met,
		)
		self.save(alert)
		return alert.id

	def get_alert(self, aid: UUID) -> Alert:
		try:
			alert = self.repository.get(aid)
		except Exception as exc:
			raise AlertNotFound(str(aid)) from exc
		if not isinstance(alert, Alert) or alert.deleted:
			raise AlertNotFound(str(aid))
		return alert

	def update_alert(self, aid: UUID, changes: dict) -> None:
		alert = self.get_alert(aid)
		alert.update(changes)
		self.save(alert)

	def delete_alert(self, aid: UUID) -> None:
		alert = self.get_alert(aid)
		alert.delete()
		self.save(alert)

	def fire_alert(self, aid: UUID, best_price: float | None) -> None:
		alert = self.get_alert(aid)
		alert.fire(datetime.now(timezone.utc).isoformat(), best_price)
		self.save(alert)

	def rearm_alert(self, aid: UUID) -> None:
		alert = self.get_alert(aid)
		alert.rearm()
		self.save(alert)

	# --- regrouping from the scraper ---

	def remap_product(self, from_id: str, to_id: str) -> int:
		"""Point every BOM line and alert on `from_id` at `to_id`. Returns how many aggregates changed."""
		db = get_db()
		changed = 0
		for doc in db.catalogue_boms.find({"items.product": from_id}, {"id": 1}):
			bom = self.get_bom(UUID(doc["id"]))
			bom.remap_product(from_id, to_id)
			self.save(bom)
			changed += 1
		for doc in db.catalogue_alerts.find({"product": from_id}, {"id": 1}):
			alert = self.get_alert(UUID(doc["id"]))
			alert.remap_product(to_id)
			self.save(alert)
			changed += 1
		return changed

	# --- project stores ---

	def set_project_sites(self, project_id: str, sites: list[str] | None) -> None:
		try:
			ps = self.repository.get(ProjectStores.create_id(project_id))
			ps.set_sites(sites)
		except Exception:
			ps = ProjectStores(project_id=project_id, sites=sites)
		self.save(ps)


class CatalogueReadModel(ProcessApplication):
	@singledispatchmethod
	def policy(self, domain_event, processing_event):
		"""ignore"""

	# BOMs

	@policy.register
	def _bom_created(self, e: Bom.Created, processing_event):
		ts = e.timestamp.isoformat()
		bid = str(e.originator_id)
		get_db().catalogue_boms.replace_one({"_id": bid}, {
			"_id": bid, "id": bid, "project_id": e.project_id, "created_by": e.created_by,
			"name": e.name, "description": e.description, "items": e.items,
			"created_at": ts, "updated_at": ts,
		}, upsert=True)

	@policy.register
	def _bom_updated(self, e: Bom.Updated, processing_event):
		get_db().catalogue_boms.update_one({"_id": str(e.originator_id)}, {"$set": {
			"name": e.name, "description": e.description, "items": e.items, "updated_at": e.timestamp.isoformat(),
		}})

	@policy.register
	def _bom_item_added(self, e: Bom.ItemAdded, processing_event):
		self._replay_bom_items(e)

	@policy.register
	def _bom_remapped(self, e: Bom.ProductRemapped, processing_event):
		self._replay_bom_items(e)

	def _replay_bom_items(self, e) -> None:
		coll = get_db().catalogue_boms
		doc = coll.find_one({"_id": str(e.originator_id)}, {"items": 1})
		if not doc:
			return
		# apply the event to a throwaway Bom carrying the projected items
		shadow = object.__new__(Bom)
		shadow.items = doc["items"]
		e.apply(shadow)
		coll.update_one({"_id": str(e.originator_id)}, {"$set": {"items": shadow.items, "updated_at": e.timestamp.isoformat()}})

	@policy.register
	def _bom_deleted(self, e: Bom.Deleted, processing_event):
		get_db().catalogue_boms.delete_one({"_id": str(e.originator_id)})

	# alerts

	@policy.register
	def _alert_created(self, e: Alert.Created, processing_event):
		aid = str(e.originator_id)
		get_db().catalogue_alerts.replace_one({"_id": aid}, {
			"_id": aid, "id": aid, "project_id": e.project_id, "user_id": e.user_id, "product": e.product,
			"type": e.type, "threshold": e.threshold, "site": e.site, "active": True,
			"condition_met": e.condition_met, "reference_price": e.reference_price,
			"last_triggered_at": None, "created_at": e.timestamp.isoformat(),
		}, upsert=True)

	@policy.register
	def _alert_updated(self, e: Alert.Updated, processing_event):
		fields = {k: v for k, v in e.changes.items() if v is not None and k in ("active", "threshold")}
		if fields:
			get_db().catalogue_alerts.update_one({"_id": str(e.originator_id)}, {"$set": fields})

	@policy.register
	def _alert_fired(self, e: Alert.Fired, processing_event):
		coll = get_db().catalogue_alerts
		fields: dict = {"condition_met": True, "last_triggered_at": e.at}
		doc = coll.find_one({"_id": str(e.originator_id)}, {"type": 1})
		if doc and doc["type"] == "price_drop":
			fields["reference_price"] = e.best_price
		coll.update_one({"_id": str(e.originator_id)}, {"$set": fields})

	@policy.register
	def _alert_rearmed(self, e: Alert.Rearmed, processing_event):
		get_db().catalogue_alerts.update_one({"_id": str(e.originator_id)}, {"$set": {"condition_met": False}})

	@policy.register
	def _alert_remapped(self, e: Alert.ProductRemapped, processing_event):
		get_db().catalogue_alerts.update_one({"_id": str(e.originator_id)}, {"$set": {"product": e.to_id}})

	@policy.register
	def _alert_deleted(self, e: Alert.Deleted, processing_event):
		get_db().catalogue_alerts.delete_one({"_id": str(e.originator_id)})

	# project stores

	@policy.register
	def _stores_created(self, e: ProjectStores.Created, processing_event):
		get_db().catalogue_project_stores.replace_one(
			{"_id": e.project_id},
			{"_id": e.project_id, "stores_id": str(e.originator_id), "sites": e.sites},
			upsert=True,
		)

	@policy.register
	def _stores_set(self, e: ProjectStores.Set, processing_event):
		# Set carries no project id; Created stored the aggregate id alongside it
		get_db().catalogue_project_stores.update_one({"stores_id": str(e.originator_id)}, {"$set": {"sites": e.sites}})


@lru_cache
def get_runner() -> SingleThreadedRunner:
	system = System(pipes=[[Catalogue, CatalogueReadModel]])
	runner = SingleThreadedRunner(system, env=get_settings().es_env())
	runner.start()
	return runner


def get_catalogue_app() -> Catalogue:
	return get_runner().get(Catalogue)
