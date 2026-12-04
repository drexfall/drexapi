from api.bookd.schemas.base import CamelModel


class UnlockResult(CamelModel):
	unlocked: bool
	unlocks_used: int
	unlocks_allowed: int | None
