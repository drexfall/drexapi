from typing import Literal

from pydantic import Field, model_validator

from api.trackistor.schemas.base import Camel, ObjectIdStr


class AlertCreate(Camel):
	product: str = ObjectIdStr
	type: Literal["price_below", "price_drop", "back_in_stock"]
	threshold: float | None = Field(default=None, gt=0)
	site: str | None = None

	@model_validator(mode="after")
	def _threshold(self):
		if self.type != "back_in_stock" and self.threshold is None:
			raise ValueError("Set a price or percentage")
		if self.type == "price_drop" and self.threshold >= 100:
			raise ValueError("Percentage must be under 100")
		return self
