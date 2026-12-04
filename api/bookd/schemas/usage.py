from api.bookd.schemas.base import CamelModel


class Usage(CamelModel):
	period: str
	unlocks_used: int
	unlocks_allowed: int | None
