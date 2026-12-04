"""Machine channel for the local PartsPulse scraper (see application/catalogue/ingest.py for the contract)."""
from fastapi import APIRouter, Depends

from application.catalogue import ingest
from application.catalogue.service import Catalogue, get_catalogue_app
from api.catalogue.dependencies import catalogue_ready, require_catalogue_token
from api.catalogue.schemas import IngestBatch, IngestRun, TaskAck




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
