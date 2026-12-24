from pydantic import Field

from api.trackistor.schemas.base import Camel


class ListItemPatch(Camel):
	"""Only what is sent changes; a null note clears it."""
	qty: int = Field(default=1, ge=1, le=100_000)
	note: str | None = Field(default=None, max_length=200)
