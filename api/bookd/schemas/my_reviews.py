from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard
from api.bookd.schemas.review import Review


class MyReview(Review):
	book: BookCard


class MyReviews(CamelModel):
	"""GET /me/reviews: every rating and review the member wrote, newest first."""
	total: int
	reviews: list[MyReview]
	next_offset: int | None
