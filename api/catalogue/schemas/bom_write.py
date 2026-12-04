from pydantic import Field

from api.catalogue.schemas.base import Camel
from api.catalogue.schemas.bom_item_write import BomItemWrite


class BomWrite(Camel):
	name: str = Field(min_length=1, max_length=120)
	description: str = Field(default="", max_length=1000)
	items: list[BomItemWrite] = Field(default=[], max_length=500)
