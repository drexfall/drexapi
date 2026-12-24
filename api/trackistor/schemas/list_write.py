from pydantic import Field

from api.trackistor.schemas.base import Camel, ListName
from api.trackistor.schemas.bom_item_write import BomItemWrite


class ListWrite(Camel):
	name: ListName
	description: str = Field(default="", max_length=1000)
	items: list[BomItemWrite] = Field(default=[], max_length=500)


class ListRename(Camel):
	name: ListName
	description: str = Field(default="", max_length=1000)
