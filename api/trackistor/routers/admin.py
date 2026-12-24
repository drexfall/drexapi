"""/trackistor/admin: the admin panel's API. Only callers whose Auth0 token grants admin:trackistor."""

from fastapi import APIRouter, Depends, HTTPException, Query, status

from api.deps import Principal, require_permission
from api.permissions import TRACKISTOR_ADMIN
from application.trackistor import admin, admin_log, members, queries

require_admin = require_permission(TRACKISTOR_ADMIN)
router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


@router.get("/waiting")
def waiting():
	"""What needs a look: uncertain matches, stores whose last check failed, requests not picked up yet."""
	return admin.waiting()


@router.get("/overview")
def overview():
	return admin.overview()


# --- checks ---


@router.get("/sync-runs")
def sync_runs():
	return queries.sync_runs()


@router.post("/sync", status_code=status.HTTP_202_ACCEPTED)
def request_check(principal: Principal = Depends(require_admin)):
	admin.request_check(principal.sub)
	return admin.tasks()


@router.get("/tasks")
def tasks():
	return admin.tasks()


@router.delete("/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def cancel_task(task_id: str, principal: Principal = Depends(require_admin)):
	try:
		admin.cancel_task(principal.sub, task_id)
	except admin.NotFound as exc:
		raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc))


# --- matches ---


@router.get("/matches")
def matches(page: int = Query(1, ge=1, le=500)):
	return admin.matches(page)


@router.post("/listings/{listing_id}/keep", status_code=status.HTTP_204_NO_CONTENT)
def keep_match(listing_id: str, principal: Principal = Depends(require_admin)):
	"""The offer is on the right part: take it off the page."""
	try:
		admin.keep_match(principal.sub, listing_id)
	except admin.NotFound as exc:
		raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc))


@router.post("/listings/{listing_id}/detach", status_code=status.HTTP_202_ACCEPTED)
def split_off(listing_id: str, principal: Principal = Depends(require_admin)):
	"""Split a wrongly grouped offer into its own part, on the scraper's next poll."""
	try:
		admin.split_off(principal.sub, listing_id)
	except admin.NotFound as exc:
		raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
	except admin.Refused as exc:
		raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
	return admin.tasks()


# --- members, log ---


@router.get("/members")
def list_members(
	q: str = Query("", max_length=100),
	role: members.Role | None = None,
	page: int = Query(1, ge=1, le=500),
):
	return members.page(q.strip(), role, page)


@router.get("/members/{username}")
def member(username: str):
	found = members.one(username)
	if not found:
		raise HTTPException(status.HTTP_404_NOT_FOUND, "Nobody with that username uses Trackistor.")
	return found


@router.get("/log")
def log(page: int = Query(1, ge=1, le=500)):
	return admin_log.page(page)
