from api.bookd.schemas.base import CamelModel


class TagSummary(CamelModel):
	tag: str
	# mean of the readers who rated this tag, 0-100, to 1 place
	average: float
	count: int


class RatingSummary(CamelModel):
	# mean rating, 0-100 (%), to 1 place; null with none yet
	average: float | None
	# how many people rated the book
	count: int
	# ratings in ten bands: [0-9, 10-19, ..., 80-89, 90-100]
	histogram: list[int]
	# how many reviews have text
	reviews: int
	# per-tag means, most-rated first
	tags: list[TagSummary] = []
