from datetime import datetime
from typing import Literal

from api.trackistor.schemas.base import Camel, ObjectIdStr
from api.trackistor.schemas.trackistor_meta import TrackistorMeta
from api.trackistor.schemas.site_result import SiteResult


class IngestRun(Camel):
	id: str = ObjectIdStr
	trigger: Literal["schedule", "manual", "cli"]
	status: Literal["running", "done", "failed"]
	started_at: datetime
	finished_at: datetime | None = None
	sites: list[SiteResult] = []
	error: str | None = None
	# when the scraper expects to sync next (it runs on someone's machine)
	next_run_at: datetime | None = None
	meta: TrackistorMeta | None = None
