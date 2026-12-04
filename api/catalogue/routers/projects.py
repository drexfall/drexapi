"""Per-project catalogue state: BOMs, price alerts, and which stores the project buys from.

Roles: viewers read BOMs and keep their own alerts; editors change BOMs and the store list.
"""
import csv
import io
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status

from application.projects.service import CommandError
from application.catalogue.service import AlertNotFound, BomNotFound, Catalogue, get_catalogue_app
from application.catalogue.pricing import alert_sites, condition_holds, price_bom, product_state
from infrastructure.persistence.catalogue import (
	get_alert_store,
	get_bom_store,
	get_catalogue_store,
	get_project_stores_store,
)
from domain.projects.aggregate import ADMIN, EDITOR, VIEWER, role_at_least
from api.catalogue.dependencies import catalogue_ready
from api.catalogue.schemas import AlertCreate, AlertPatch, BomItemWrite, BomWrite, ProjectStoresWrite
from api.projects.dependencies import RoleContext, require_role

router = APIRouter(prefix="/projects/{pid}", tags=["catalogue"], dependencies=[Depends(catalogue_ready)])


def _app() -> Catalogue:
	return get_catalogue_app()


def _project_sites(ctx: RoleContext) -> list[str] | None:
	return get_project_stores_store().sites_for(str(ctx.pid))


def _known_sites() -> set[str]:
	return {s["key"] for s in get_catalogue_store().meta()["sites"]}


def _product_exists(product_id: str) -> None:
	if not get_catalogue_store().product_exists(product_id):
		raise HTTPException(status.HTTP_404_NOT_FOUND, "No product with that id.")


# --- stores ---


@router.get("/stores")
def get_stores(ctx: RoleContext = Depends(require_role(VIEWER))):
	return {"sites": _project_sites(ctx)}


@router.put("/stores")
def put_stores(body: ProjectStoresWrite, ctx: RoleContext = Depends(require_role(EDITOR)), app: Catalogue = Depends(_app)):
	if body.sites is not None:
		known = _known_sites()
		unknown = [s for s in body.sites if s not in known]
		if unknown:
			raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Unknown store: {', '.join(unknown)}")
	app.set_project_sites(str(ctx.pid), body.sites)
	return {"sites": body.sites}


# --- BOMs ---


def _bom_doc(ctx: RoleContext, bid: UUID) -> dict:
	doc = get_bom_store().get_in_project(str(bid), str(ctx.pid))
	if not doc:
		raise HTTPException(status.HTTP_404_NOT_FOUND, "No BOM with that id.")
	return doc


def _bom_out(doc: dict, sites: list[str] | None, *, lines: bool) -> dict:
	priced = price_bom(doc["items"], sites)
	out = {
		"id": doc["id"], "name": doc["name"], "description": doc.get("description") or None,
		"updatedAt": doc["updated_at"], "summary": priced["summary"],
	}
	if lines:
		out["lines"] = priced["lines"]
	return out


@router.get("/boms")
def list_boms(ctx: RoleContext = Depends(require_role(VIEWER))):
	sites = _project_sites(ctx)
	docs = get_bom_store().list_for_project(str(ctx.pid))
	return [_bom_out(d, sites, lines=False) for d in docs]


@router.post("/boms", status_code=status.HTTP_201_CREATED)
def create_bom(body: BomWrite, ctx: RoleContext = Depends(require_role(EDITOR)), app: Catalogue = Depends(_app)):
	bid = app.create_bom(
		project_id=str(ctx.pid), created_by=ctx.principal.sub, name=body.name,
		description=body.description, items=[i.model_dump() for i in body.items],
	)
	return {"id": str(bid)}


@router.get("/boms/{bid}")
def get_bom(bid: UUID, ctx: RoleContext = Depends(require_role(VIEWER))):
	return _bom_out(_bom_doc(ctx, bid), _project_sites(ctx), lines=True)


@router.put("/boms/{bid}")
def put_bom(bid: UUID, body: BomWrite, ctx: RoleContext = Depends(require_role(EDITOR)), app: Catalogue = Depends(_app)):
	_bom_doc(ctx, bid)
	app.update_bom(bid, name=body.name, description=body.description, items=[i.model_dump() for i in body.items])
	return {"id": str(bid)}


@router.post("/boms/{bid}/items", status_code=status.HTTP_201_CREATED)
def add_bom_item(bid: UUID, body: BomItemWrite, ctx: RoleContext = Depends(require_role(EDITOR)), app: Catalogue = Depends(_app)):
	_bom_doc(ctx, bid)
	_product_exists(body.product)
	app.add_bom_item(bid, product=body.product, qty=body.qty, note=body.note)
	return {"id": str(bid)}


@router.delete("/boms/{bid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_bom(bid: UUID, ctx: RoleContext = Depends(require_role(EDITOR)), app: Catalogue = Depends(_app)):
	_bom_doc(ctx, bid)
	try:
		app.delete_bom(bid)
	except BomNotFound:
		pass


@router.get("/boms/{bid}/export.csv")
def export_bom(bid: UUID, ctx: RoleContext = Depends(require_role(VIEWER))):
	doc = _bom_doc(ctx, bid)
	lines = price_bom(doc["items"], _project_sites(ctx))["lines"]
	buf = io.StringIO()
	w = csv.writer(buf, quoting=csv.QUOTE_ALL)
	w.writerow(["Part", "Qty", "Note", "Best store", "Unit price (INR)", "Line total (INR)", "Link"])
	for line in lines:
		best = line["best"] or {}
		w.writerow([
			(line["product"] or {}).get("name"), line["qty"], line["note"] or "",
			best.get("site", ""), best.get("price", ""), line["lineTotal"] if line["lineTotal"] is not None else "",
			best.get("url", ""),
		])
	name = "".join(c if c.isalnum() or c in "._-" else "_" for c in doc["name"])
	return Response(
		buf.getvalue(), media_type="text/csv; charset=utf-8",
		headers={"content-disposition": f'attachment; filename="{name}.csv"'},
	)


# --- alerts (personal: each member sees and manages their own) ---


def _alert_doc(ctx: RoleContext, aid: UUID) -> dict:
	doc = get_alert_store().get_in_project(str(aid), str(ctx.pid))
	# project admins may remove anyone's alert; nobody else sees other people's
	if not doc or (doc["user_id"] != ctx.principal.sub and not role_at_least(ctx.role, ADMIN)):
		raise HTTPException(status.HTTP_404_NOT_FOUND, "No alert with that id.")
	return doc


@router.get("/alerts")
def list_alerts(ctx: RoleContext = Depends(require_role(VIEWER))):
	sites = _project_sites(ctx)
	docs = get_alert_store().list_for_member(str(ctx.pid), ctx.principal.sub)
	products = {p["id"]: p for p in get_catalogue_store().products([d["product"] for d in docs])}
	out = []
	for d in docs:
		p = products.get(d["product"])
		out.append({
			"id": d["id"], "type": d["type"], "threshold": d.get("threshold"), "site": d.get("site"),
			"active": d["active"], "conditionMet": d["condition_met"], "referencePrice": d.get("reference_price"),
			"lastTriggeredAt": d.get("last_triggered_at"),
			"product": {"_id": p["id"], "name": p["name"], "slug": p["slug"], "image": p.get("image")} if p else None,
			"state": product_state(d["product"], alert_sites(d.get("site"), sites)) if p else None,
		})
	return out


@router.post("/alerts", status_code=status.HTTP_201_CREATED)
def create_alert(body: AlertCreate, ctx: RoleContext = Depends(require_role(VIEWER)), app: Catalogue = Depends(_app)):
	_product_exists(body.product)
	if body.site and body.site not in _known_sites():
		raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown store")
	state = product_state(body.product, alert_sites(body.site, _project_sites(ctx)))
	if body.type == "price_drop" and state["bestPrice"] is None:
		raise HTTPException(
			status.HTTP_400_BAD_REQUEST,
			"No store has this in stock right now, so there is no price to measure a drop from. "
			"Use a back-in-stock alert instead.",
		)
	condition_met = condition_holds(body.type, state, body.threshold, state["bestPrice"])
	try:
		aid = app.create_alert(
			project_id=str(ctx.pid), user_id=ctx.principal.sub, product=body.product, type=body.type,
			threshold=body.threshold, site=body.site, reference_price=state["bestPrice"], condition_met=condition_met,
		)
	except CommandError as exc:
		raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
	return {"id": str(aid), "conditionMet": condition_met, "state": state}


@router.patch("/alerts/{aid}")
def patch_alert(aid: UUID, body: AlertPatch, ctx: RoleContext = Depends(require_role(VIEWER)), app: Catalogue = Depends(_app)):
	_alert_doc(ctx, aid)
	app.update_alert(aid, body.model_dump(exclude_none=True))
	return {"id": str(aid)}


@router.delete("/alerts/{aid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_alert(aid: UUID, ctx: RoleContext = Depends(require_role(VIEWER)), app: Catalogue = Depends(_app)):
	_alert_doc(ctx, aid)
	try:
		app.delete_alert(aid)
	except AlertNotFound:
		pass
