from domain.bookd.tiers import LockReason

from api.bookd.schemas.base import CamelModel


class ChapterSummary(CamelModel):
	idx: int
	title: str
	words: int
	locked: LockReason | None
