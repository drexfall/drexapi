from api.trackistor.schemas.base import Camel


class SiteResult(Camel):
	site: str
	ok: bool
	listings_seen: int = 0
	listings_created: int = 0
	price_changes: int = 0
	details_fetched: int = 0
	requests: int = 0
	errors: list[str] = []
	duration_ms: int = 0
