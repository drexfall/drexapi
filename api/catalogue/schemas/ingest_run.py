from datetime import datetime
from typing import Literal

from api.catalogue.schemas.base import Camel, ObjectIdStr
from api.catalogue.schemas.catalogue_meta import CatalogueMeta
from api.catalogue.schemas.site_result import SiteResult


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
	meta: CatalogueMeta | None = None
