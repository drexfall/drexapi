from pydantic import Field

from api.catalogue.schemas.base import Camel


class TaskAck(Camel):
	ids: list[str] = Field(max_length=500)
