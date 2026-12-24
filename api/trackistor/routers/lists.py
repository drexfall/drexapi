"""/trackistor/lists: a member's own lists of parts to buy."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from api.deps import Principal, require_principal
from api.trackistor.export import bom_csv
from api.trackistor.limits import limited_member
from api.trackistor.schemas import BomItemWrite, ListItemPatch, ListRename, ListWrite
from application.projects.service import CommandError
from application.trackistor import lists
from application.trackistor.service import MAX_LISTS, BomNotFound, Trackistor, get_trackistor_app
from infrastructure.persistence.trackistor import get_bom_store, get_trackistor_store

router = APIRouter(prefix="/lists")
writer = limited_member("lists", 120)


def _app() -> Trackistor:
	return get_trackistor_app()


def _own(principal: Principal, lid: UUID) -> dict:
	doc = get_bom_store().get_owned(str(lid), principal.sub)
	if not doc:
		raise HTTPException(status.HTTP_404_NOT_FOUND, "You have no list with that id.")
	return doc


def _in_catalogue(ids: set[str]) -> None:
	if len(get_trackistor_store().products(list(ids))) < len(ids):
		raise HTTPException(status.HTTP_404_NOT_FOUND, "No part with that id.")


@router.get("")
def my_lists(principal: Principal = Depends(require_principal)):
	return lists.mine(principal.sub)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_list(body: ListWrite, principal: Principal = Depends(writer), app: Trackistor = Depends(_app)):
	if get_bom_store().count_for_owner(principal.sub) >= MAX_LISTS:
		raise HTTPException(status.HTTP_400_BAD_REQUEST, f"You can keep up to {MAX_LISTS} lists. Delete one first.")
	_in_catalogue({i.product for i in body.items})
	lid = app.create_bom(
		project_id="", created_by=principal.sub, name=body.name, description=body.description,
		items=[i.model_dump() for i in body.items],
	)
	return {"id": str(lid)}


@router.get("/{lid}")
def get_list(lid: UUID, principal: Principal = Depends(require_principal)):
	return lists.detail(_own(principal, lid))


@router.patch("/{lid}", status_code=status.HTTP_204_NO_CONTENT)
def rename_list(lid: UUID, body: ListRename, principal: Principal = Depends(writer), app: Trackistor = Depends(_app)):
	_own(principal, lid)
	app.rename_bom(lid, name=body.name, description=body.description)


@router.delete("/{lid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_list(lid: UUID, principal: Principal = Depends(writer), app: Trackistor = Depends(_app)):
	_own(principal, lid)
	try:
		app.delete_bom(lid)
	except BomNotFound:
		pass


@router.post("/{lid}/items", status_code=status.HTTP_204_NO_CONTENT)
def add_item(lid: UUID, body: BomItemWrite, principal: Principal = Depends(writer), app: Trackistor = Depends(_app)):
	"""A part that is on the list already gets the quantity added."""
	_own(principal, lid)
	_in_catalogue({body.product})
	try:
		app.add_bom_item(lid, product=body.product, qty=body.qty, note=body.note)
	except CommandError as exc:
		raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


@router.patch("/{lid}/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def change_item(
	lid: UUID, item_id: str, body: ListItemPatch,
	principal: Principal = Depends(writer), app: Trackistor = Depends(_app),
):
	_own(principal, lid)
	try:
		app.change_bom_item(lid, item_id, body.model_dump(exclude_unset=True))
	except BomNotFound:
		raise HTTPException(status.HTTP_404_NOT_FOUND, "That part is no longer on the list.")


@router.delete("/{lid}/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_item(lid: UUID, item_id: str, principal: Principal = Depends(writer), app: Trackistor = Depends(_app)):
	_own(principal, lid)
	try:
		app.remove_bom_item(lid, item_id)
	except BomNotFound:
		pass


@router.get("/{lid}/export.csv")
def export_list(lid: UUID, principal: Principal = Depends(require_principal)):
	doc = _own(principal, lid)
	return bom_csv(doc["name"], lists.detail(doc)["lines"])
