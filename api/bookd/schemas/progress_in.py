from pydantic import Field

from api.bookd.schemas.base import CamelModel


class ProgressIn(CamelModel):
	chapter_idx: int = Field(ge=0)
	paragraph: int = Field(default=0, ge=0, le=100_000)
