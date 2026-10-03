"""Machine channel for the local PartsPulse scraper (see es/catalogue/ingest.py for the contract)."""
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, status

from es.catalogue import ingest
from es.catalogue.app import Catalogue, get_catalogue_app
from es.config import Settings, get_settings
from fastapp.routers.catalogue import catalogue_ready
from fastapp.schemas_catalogue import IngestBatch, IngestRun, TaskAck


def require_catalogue_token(
	authorization: str | None = Header(default=None),
	settings: Settings = Depends(get_settings),
) -> None:
	if not settings.catalogue_ingest_token:
		raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "ingest token not configured")
	parts = (authorization or "").split()
	if len(parts) != 2 or parts[0].lower() != "bearer":
		raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
	if not hmac.compare_digest(parts[1], settings.catalogue_ingest_token):
		raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid ingest token")


router = APIRouter(
	prefix="/ingest/catalogue",
	tags=["catalogue-ingest"],
	dependencies=[Depends(require_catalogue_token), Depends(catalogue_ready)],
)


def _app() -> Catalogue:
	return get_catalogue_app()


@router.post("/batch")
def push_batch(body: IngestBatch, app: Catalogue = Depends(_app)):
	return ingest.apply_batch(
		app,
		products=[p.doc() for p in body.products],
		listings=[x.doc() for x in body.listings],
		price_points=[x.doc() for x in body.price_points],
		tombstones=[t.doc() for t in body.tombstones],
	)


@router.post("/runs")
def push_run(body: IngestRun, app: Catalogue = Depends(_app)):
	run = body.model_dump(by_alias=True, exclude_none=True, exclude={"meta"})
	meta = body.meta.doc() if body.meta else None
	return ingest.record_run(app, run, meta)


@router.get("/tasks")
def get_tasks():
	return {"terms": ingest.terms_to_sync(), "tasks": ingest.pending_tasks()}


@router.post("/tasks/ack")
def ack(body: TaskAck):
	return {"acked": ingest.ack_tasks(body.ids)}
