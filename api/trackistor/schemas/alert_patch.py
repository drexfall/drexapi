from pydantic import Field

from api.trackistor.schemas.base import Camel


class AlertPatch(Camel):
	active: bool | None = None
	threshold: float | None = Field(default=None, gt=0)
