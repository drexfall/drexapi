"""Catalogue application (BOM / Alert / ProjectStores commands) + system.

The projection lives in infrastructure/projections/catalogue.py."""
from datetime import datetime, timezone
from functools import lru_cache
from uuid import UUID, uuid4

from eventsourcing.application import Application
from eventsourcing.system import SingleThreadedRunner, System

from application.projects.service import CommandError, ProjectNotFound
from infrastructure.config import get_settings

from domain.catalogue.aggregate import ALERT_TYPES, Alert, Bom, ProjectStores
from infrastructure.persistence.catalogue import get_alert_store, get_bom_store
from infrastructure.projections.catalogue import CatalogueReadModel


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
	system = System(pipes=[[Catalogue, CatalogueReadModel]])
	runner = SingleThreadedRunner(system, env=get_settings().es_env())
	runner.start()
	return runner


def get_catalogue_app() -> Catalogue:
	return get_runner().get(Catalogue)
