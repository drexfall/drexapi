from datetime import datetime
from typing import Literal

from api.trackistor.schemas.base import Camel, ObjectIdStr


class IngestListing(Camel):
	id: str = ObjectIdStr
	product: str = ObjectIdStr
	site: str
	external_id: str
	url: str
	title: str
	sku: str | None = None
	image: str | None = None
	brand: str | None = None
	price: float
	mrp: float | None = None
	in_stock: bool
	category: str | None = None
	# parsed store description: {sections, specs, docs}
	info: dict | None = None
	# how detailed `info` is; the product page shows the richest description
	info_score: int = 0
	match_score: float | None = None
	match_method: Literal["auto", "new", "manual"] = "auto"
	last_seen_at: datetime
	updated_at: datetime | None = None
