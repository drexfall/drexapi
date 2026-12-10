from api.bookd.schemas.base import CamelModel


class Usage(CamelModel):
	period: str
	unlocks_used: int
	unlocks_allowed: int | None
	# books lent this month, and how many the plan allows
	lends_used: int = 0
	lends_allowed: int = 0
	# Lifetime only: books opened in full this calendar year, and the cap; null otherwise
	books_this_year: int | None = None
	yearly_cap: int | None = None
