from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.rating_summary import RatingSummary
from api.bookd.schemas.review import Review


class BookReviews(CamelModel):
	"""GET /books/:slug/reviews."""
	summary: RatingSummary
	# the signed-in reader's own review of the book, kept out of `reviews`
	mine: Review | None
	# everyone else's reviews with text, newest first
	reviews: list[Review]
	# pass as ?offset= for the next page; null on the last
	next_offset: int | None
