from api.bookd.schemas.base import CamelModel


class Progress(CamelModel):
	chapter_idx: int
	paragraph: int
	percent: int
	updated_at: str
