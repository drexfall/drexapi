from api.bookd.schemas.base import CamelModel


class NarrationTrack(CamelModel):
	idx: int
	title: str
	url: str | None
	duration_sec: int | None
