from fastapi import APIRouter, Depends, HTTPException, Query, status

from application.trackistor import members, queries
from application.trackistor.ingest import record_search
from infrastructure.persistence.trackistor import (
	get_trackistor_store,
	get_notification_store,
)
from api.trackistor.dependencies import trackistor_ready
from api.trackistor.limits import limited, limited_member
from api.trackistor.routers import admin, lists
from api.trackistor.schemas import SearchWrite
from api.deps import Principal, optional_principal, require_principal
from api.permissions import TRACKISTOR_ADMIN

router = APIRouter(prefix="/trackistor", tags=["trackistor"], dependencies=[Depends(trackistor_ready)])
router.include_router(lists.router)
router.include_router(admin.router)

searching = Depends(limited("search", guest=60, member=120))
reading = Depends(limited("read", guest=240, member=480))


@router.get("/me")
def me(principal: Principal = Depends(require_principal)):
	"""The caller's account and role, asked for once each time they open the app."""
	return members.visit(principal.sub, "admin" if principal.can(TRACKISTOR_ADMIN) else "user")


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


@router.get("/products", dependencies=[searching])
def search_products(
	q: str = Query("", max_length=100),
	category: str | None = Query(None, max_length=60),
	site: str | None = Query(None, max_length=60),
	in_stock: bool = Query(False, alias="inStock"),
	sort: str | None = Query(None, pattern="^(relevance|price|stores)$"),
	page: int = Query(1, ge=1, le=200),
):
	q = q.strip()
	return queries.search_products(
		q=q, category=category, site=site, in_stock=in_stock,
		sort=sort or ("relevance" if q else "stores"), page=page,
	)


@router.get("/products/suggest", dependencies=[searching])
def suggest(q: str = Query("", max_length=100)):
	return queries.suggest(q)


@router.post("/searches", status_code=status.HTTP_204_NO_CONTENT)
def note_search(body: SearchWrite, principal: Principal = Depends(limited_member("searches", 30))):
	"""What members look for tells the scraper which parts to look up in stores without a full
	catalogue. The app sends a search once someone uses it, not on every key press."""
	record_search(body.q)


def _product(slug: str) -> dict:
	p = queries.find_product(slug)
	if not p:
		raise HTTPException(status.HTTP_404_NOT_FOUND, "No product with that address.")
	return p


@router.get("/products/{slug}", dependencies=[reading])
def product(slug: str):
	return queries.product_detail(_product(slug))


@router.get("/products/{slug}/history", dependencies=[reading])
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
