from pydantic import Field

from api.trackistor.schemas.base import Camel


class SearchWrite(Camel):
	q: str = Field(min_length=2, max_length=60)
