from pydantic import Field

from api.catalogue.schemas.base import Camel, ObjectIdStr


class BomItemWrite(Camel):
	id: str | None = None
	product: str = ObjectIdStr
	qty: int = Field(ge=1, le=100_000)
	note: str | None = Field(default=None, max_length=200)
