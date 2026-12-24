import random
import time
from collections.abc import Callable
from datetime import datetime, timezone
from functools import lru_cache
from uuid import UUID, uuid4

from eventsourcing.application import AggregateNotFoundError, Application
from eventsourcing.persistence import IntegrityError
from eventsourcing.system import SingleThreadedRunner, System

from application.projects.service import CommandError, ProjectNotFound
from infrastructure.config import get_settings

from domain.trackistor.aggregate import ALERT_TYPES, Alert, Bom, ProjectStores
from infrastructure.persistence.trackistor import (
	TrackistorUnavailable,
	get_alert_store,
	get_bom_store,
	get_member_store,
	get_notification_store,
)
from infrastructure.projections.trackistor import TrackistorReadModel


MAX_LISTS = 200
MAX_ITEMS = 500
MAX_QTY = 100_000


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


def _item(bom: Bom, item_id: str) -> dict:
	item = next((i for i in bom.items if i["id"] == item_id), None)
	if item is None:
		raise BomNotFound(item_id)
	return item


class Trackistor(Application):
	# pinned: the event store keys tables, env vars and notification logs on this name
	name = "Catalogue"

	# --- BOMs ---

	def create_bom(self, *, project_id: str, created_by: str, name: str, description: str = "", items=()) -> UUID:
		bom = Bom(project_id=project_id, created_by=created_by, name=name, description=description, items=_items(list(items)))
		self.save(bom)
		return bom.id

	def get_bom(self, bid: UUID) -> Bom:
		try:
			bom = self.repository.get(bid)
		except AggregateNotFoundError:
			bom = self._bom_from_read_model(bid)
		if not isinstance(bom, Bom) or bom.deleted:
			raise BomNotFound(str(bid))
		return bom

	def _bom_from_read_model(self, bid: UUID) -> Bom:
		"""The default event store is in memory, so a restart forgets every BOM while its read model
		stays in Mongo. Carry on from there: the BOM's history starts over with its next change."""
		doc = get_bom_store().get(str(bid))
		if doc is None:
			raise BomNotFound(str(bid))
		return Bom._create(
			Bom.Created, id=bid, timestamp=datetime.fromisoformat(doc["created_at"]),
			**{k: doc[k] for k in ("project_id", "created_by", "name", "description", "items")},
		)

	def _change_bom(self, bid: UUID, change: Callable[[Bom], None], attempts: int = 8) -> None:
		"""Load, change, save. Two changes at once clash on save, so the later one waits a moment
		and starts over."""
		for i in range(attempts):
			bom = self.get_bom(bid)
			change(bom)
			try:
				self.save(bom)
				return
			except IntegrityError:
				if i == attempts - 1:
					raise
				time.sleep(random.uniform(0, 0.03 * (i + 1)))

	def update_bom(self, bid: UUID, *, name: str, description: str, items: list[dict]) -> None:
		self._change_bom(bid, lambda bom: bom.update(name, description, _items(items)))

	def rename_bom(self, bid: UUID, *, name: str, description: str) -> None:
		self._change_bom(bid, lambda bom: bom.rename(name, description))

	def add_bom_item(self, bid: UUID, *, product: str, qty: int, note: str | None = None) -> None:
		def add(bom: Bom) -> None:
			same = next((i for i in bom.items if i["product"] == product), None)
			if same is None and len(bom.items) >= MAX_ITEMS:
				raise CommandError(f"A list holds up to {MAX_ITEMS} parts.")
			if same and same["qty"] + qty > MAX_QTY:
				raise CommandError(f"A list holds up to {MAX_QTY:,} of one part.")
			bom.add_item(uuid4().hex, product, qty, note)

		self._change_bom(bid, add)

	def change_bom_item(self, bid: UUID, item_id: str, changes: dict) -> None:
		"""`changes`: a new `qty`, a new `note`, or both."""

		def change(bom: Bom) -> None:
			item = _item(bom, item_id)
			bom.change_item(item_id, changes.get("qty", item["qty"]), changes.get("note", item.get("note")))

		self._change_bom(bid, change)

	def remove_bom_item(self, bid: UUID, item_id: str) -> None:
		def remove(bom: Bom) -> None:
			_item(bom, item_id)
			bom.remove_item(item_id)

		self._change_bom(bid, remove)

	def delete_bom(self, bid: UUID) -> None:
		self._change_bom(bid, lambda bom: bom.delete())

	def erase(self, sub: str) -> None:
		"""Forget a member: their lists, alerts, notifications and visits. BOMs made in a drexapi
		project stay, because the project's other members use them."""
		try:
			docs = get_bom_store().list_for_owner(sub)
		except TrackistorUnavailable:
			return  # no database, so nothing was kept
		for doc in docs:
			if not doc["project_id"]:
				self.delete_bom(UUID(doc["id"]))
		for aid in get_alert_store().ids_for_user(sub):
			self.delete_alert(UUID(aid))
		get_notification_store().delete_for_user(sub)
		get_member_store().delete(sub)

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
		changed = 0
		for bid in get_bom_store().ids_using(from_id):
			bom = self.get_bom(UUID(bid))
			bom.remap_product(from_id, to_id)
			self.save(bom)
			changed += 1
		for aid in get_alert_store().ids_using(from_id):
			alert = self.get_alert(UUID(aid))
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


@lru_cache
def get_runner() -> SingleThreadedRunner:
	system = System(pipes=[[Trackistor, TrackistorReadModel]])
	runner = SingleThreadedRunner(system, env=get_settings().es_env())
	runner.start()
	return runner


def get_trackistor_app() -> Trackistor:
	return get_runner().get(Trackistor)
