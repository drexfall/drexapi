from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

ObjectIdStr = Field(pattern=r"^[a-f0-9]{24}$")


class Camel(BaseModel):
	model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

	def doc(self) -> dict:
		return self.model_dump(by_alias=True, exclude_none=True)
