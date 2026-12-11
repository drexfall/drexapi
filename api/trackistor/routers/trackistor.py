from fastapi import APIRouter, Depends, HTTPException, Query, status

from application.trackistor import queries
from application.trackistor.ingest import pending_tasks, queue_task, record_search
from infrastructure.persistence.trackistor import (
	get_trackistor_store,
	get_notification_store,
)
from api.trackistor.dependencies import trackistor_ready
from api.deps import Principal, optional_principal, require_permission, require_principal
from api.permissions import TRACKISTOR_ADMIN




router = APIRouter(prefix="/trackistor", tags=["trackistor"], dependencies=[Depends(trackistor_ready)])
require_admin = require_permission(TRACKISTOR_ADMIN)


@router.get("/sites")
def list_sites(principal: Principal | None = Depends(optional_principal)):
	# raw scraper errors can carry hosts, paths or proxy details: admins only
	return queries.sites(with_errors=bool(principal and principal.can(TRACKISTOR_ADMIN)))


@router.get("/categories")
def list_categories():
	return queries.categories()


@router.get("/status")
def sync_status():
	return queries.status()


@router.get("/products")
def search_products(
	q: str = Query("", max_length=100),
	category: str | None = None,
	site: str | None = None,
	in_stock: bool = Query(False, alias="inStock"),
	sort: str | None = Query(None, pattern="^(relevance|price|stores)$"),
	page: int = Query(1, ge=1, le=200),
):
	q = q.strip()
	if q and page == 1:
		record_search(q)
	return queries.search_products(
		q=q, category=category, site=site, in_stock=in_stock,
		sort=sort or ("relevance" if q else "stores"), page=page,
	)


@router.get("/products/suggest")
def suggest(q: str = ""):
	return queries.suggest(q)


def _product(slug: str) -> dict:
	p = queries.find_product(slug)
	if not p:
		raise HTTPException(status.HTTP_404_NOT_FOUND, "No product with that address.")
	return p


@router.get("/products/{slug}")
def product(slug: str):
	return queries.product_detail(_product(slug))


@router.get("/products/{slug}/history")
def product_history(slug: str, days: int = Query(90, ge=0, le=3650)):
	return queries.history(_product(slug), days)


# --- notifications (fired alerts) ---


@router.get("/notifications")
def notifications(principal: Principal = Depends(require_principal)):
	store = get_notification_store()
	rows = store.list_for_user(principal.sub, 50)
	products = {
		p["id"]: {"name": p["name"], "slug": p["slug"]}
		for p in get_trackistor_store().products([r["product"] for r in rows])
	}
	return {
		"items": [
			{
				"id": r["id"], "message": r["message"], "read": r["read"], "createdAt": r["createdAt"],
				"projectId": r["project_id"], "product": products.get(r["product"]),
			}
			for r in rows
		],
		"unread": store.unread_count(principal.sub),
	}


@router.post("/notifications/read-all", status_code=status.HTTP_204_NO_CONTENT)
def read_all(principal: Principal = Depends(require_principal)):
	get_notification_store().mark_all_read(principal.sub)


# --- admin: the scraper runs on a local machine, so admin actions are queued for its next poll ---


@router.get("/admin/sync-runs")
def sync_runs(principal: Principal = Depends(require_admin)):
	return queries.sync_runs()


@router.post("/admin/sync", status_code=status.HTTP_202_ACCEPTED)
def request_sync(principal: Principal = Depends(require_admin)):
	return queue_task("sync", principal.sub)


@router.get("/admin/tasks")
def tasks(principal: Principal = Depends(require_admin)):
	return pending_tasks()


@router.post("/admin/listings/{listing_id}/detach", status_code=status.HTTP_202_ACCEPTED)
def request_detach(listing_id: str, principal: Principal = Depends(require_admin)):
	"""Split a wrongly grouped listing into its own product, on the scraper's next poll."""
	if not get_trackistor_store().listing_exists(listing_id):
		raise HTTPException(status.HTTP_404_NOT_FOUND, "No listing with that id.")
	return queue_task("detach", principal.sub, listingId=listing_id)
