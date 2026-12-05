from datetime import datetime

from pydantic import Field

from api.trackistor.schemas.base import Camel, ObjectIdStr


class Tombstone(Camel):
	"""A product the scraper deleted. `into` is where its listings went, when known (merge, rematch)."""
	product_id: str = ObjectIdStr
	into: str | None = Field(default=None, pattern=r"^[a-f0-9]{24}$")
	at: datetime
