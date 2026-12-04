from domain.bookd.tiers import LockReason

from api.bookd.schemas.base import CamelModel


class ApiError(CamelModel):
	error: str
	message: str
	reason: LockReason | None = None
