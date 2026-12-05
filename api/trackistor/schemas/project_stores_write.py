from api.trackistor.schemas.base import Camel


class ProjectStoresWrite(Camel):
	# None: every store
	sites: list[str] | None
