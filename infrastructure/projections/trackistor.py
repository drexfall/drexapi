from eventsourcing.dispatch import singledispatchmethod
from eventsourcing.system import ProcessApplication

from domain.trackistor.aggregate import Alert, Bom, ProjectStores
from infrastructure.persistence.trackistor import get_alert_store, get_bom_store, get_project_stores_store


class TrackistorReadModel(ProcessApplication):
	# pinned: the event store keys tracking records on this name
	name = "CatalogueReadModel"

	@singledispatchmethod
	def policy(self, domain_event, processing_event):
		"""ignore"""

	# BOMs

	@policy.register
	def _bom_created(self, e: Bom.Created, processing_event):
		ts = e.timestamp.isoformat()
		get_bom_store().upsert({
			"id": str(e.originator_id), "project_id": e.project_id, "created_by": e.created_by,
			"name": e.name, "description": e.description, "items": e.items,
			"created_at": ts, "updated_at": ts,
		})

	@policy.register
	def _bom_updated(self, e: Bom.Updated, processing_event):
		get_bom_store().patch(str(e.originator_id), {
			"name": e.name, "description": e.description, "items": e.items, "updated_at": e.timestamp.isoformat(),
		})

	@policy.register
	def _bom_renamed(self, e: Bom.Renamed, processing_event):
		get_bom_store().patch(str(e.originator_id), {
			"name": e.name, "description": e.description, "updated_at": e.timestamp.isoformat(),
		})

	@policy.register
	def _bom_item_added(self, e: Bom.ItemAdded, processing_event):
		self._replay_bom_items(e)

	@policy.register
	def _bom_item_changed(self, e: Bom.ItemChanged, processing_event):
		self._replay_bom_items(e)

	@policy.register
	def _bom_item_removed(self, e: Bom.ItemRemoved, processing_event):
		self._replay_bom_items(e)

	@policy.register
	def _bom_remapped(self, e: Bom.ProductRemapped, processing_event):
		self._replay_bom_items(e)

	def _replay_bom_items(self, e) -> None:
		store = get_bom_store()
		doc = store.get(str(e.originator_id))
		if not doc:
			return
		# apply the event to a throwaway Bom carrying the projected items
		shadow = object.__new__(Bom)
		shadow.items = doc["items"]
		e.apply(shadow)
		store.patch(str(e.originator_id), {"items": shadow.items, "updated_at": e.timestamp.isoformat()})

	@policy.register
	def _bom_deleted(self, e: Bom.Deleted, processing_event):
		get_bom_store().delete(str(e.originator_id))

	# alerts

	@policy.register
	def _alert_created(self, e: Alert.Created, processing_event):
		get_alert_store().upsert({
			"id": str(e.originator_id), "project_id": e.project_id, "user_id": e.user_id, "product": e.product,
			"type": e.type, "threshold": e.threshold, "site": e.site, "active": True,
			"condition_met": e.condition_met, "reference_price": e.reference_price,
			"last_triggered_at": None, "created_at": e.timestamp.isoformat(),
		})

	@policy.register
	def _alert_updated(self, e: Alert.Updated, processing_event):
		fields = {k: v for k, v in e.changes.items() if v is not None and k in ("active", "threshold")}
		if fields:
			get_alert_store().patch(str(e.originator_id), fields)

	@policy.register
	def _alert_fired(self, e: Alert.Fired, processing_event):
		store = get_alert_store()
		fields: dict = {"condition_met": True, "last_triggered_at": e.at}
		doc = store.get(str(e.originator_id))
		if doc and doc["type"] == "price_drop":
			fields["reference_price"] = e.best_price
		store.patch(str(e.originator_id), fields)

	@policy.register
	def _alert_rearmed(self, e: Alert.Rearmed, processing_event):
		get_alert_store().patch(str(e.originator_id), {"condition_met": False})

	@policy.register
	def _alert_remapped(self, e: Alert.ProductRemapped, processing_event):
		get_alert_store().patch(str(e.originator_id), {"product": e.to_id})

	@policy.register
	def _alert_deleted(self, e: Alert.Deleted, processing_event):
		get_alert_store().delete(str(e.originator_id))

	# project stores

	@policy.register
	def _stores_created(self, e: ProjectStores.Created, processing_event):
		get_project_stores_store().upsert(e.project_id, str(e.originator_id), e.sites)

	@policy.register
	def _stores_set(self, e: ProjectStores.Set, processing_event):
		# Set carries no project id; Created stored the aggregate id alongside it
		get_project_stores_store().set_sites(str(e.originator_id), e.sites)
