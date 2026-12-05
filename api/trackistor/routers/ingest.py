from fastapi import APIRouter, Depends

from application.trackistor import ingest
from application.trackistor.service import Trackistor, get_trackistor_app
from api.trackistor.dependencies import trackistor_ready, require_trackistor_token
from api.trackistor.schemas import IngestBatch, IngestRun, TaskAck




router = APIRouter(
	prefix="/ingest/trackistor",
	tags=["trackistor-ingest"],
	dependencies=[Depends(require_trackistor_token), Depends(trackistor_ready)],
)


def _app() -> Trackistor:
	return get_trackistor_app()


@router.post("/batch")
def push_batch(body: IngestBatch, app: Trackistor = Depends(_app)):
	return ingest.apply_batch(
		app,
		products=[p.doc() for p in body.products],
		listings=[x.doc() for x in body.listings],
		price_points=[x.doc() for x in body.price_points],
		tombstones=[t.doc() for t in body.tombstones],
	)


@router.post("/runs")
def push_run(body: IngestRun, app: Trackistor = Depends(_app)):
	run = body.model_dump(by_alias=True, exclude_none=True, exclude={"meta"})
	meta = body.meta.doc() if body.meta else None
	return ingest.record_run(app, run, meta)


@router.get("/tasks")
def get_tasks():
	return {"terms": ingest.terms_to_sync(), "tasks": ingest.pending_tasks()}


@router.post("/tasks/ack")
def ack(body: TaskAck):
	return {"acked": ingest.ack_tasks(body.ids)}
