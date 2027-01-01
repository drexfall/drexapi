from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.continue_card import ContinueCard
from api.bookd.schemas.rating_summary import RatingSummary


class ReadingMonth(CamelModel):
	# "2026-12"
	month: str
	books: int


class ReadingGenre(CamelModel):
	name: str
	books: int


class ReadingBook(ContinueCard):
	# they've reached its last chapter
	finished: bool


class Reading(CamelModel):
	"""GET /me/reading: the member's own reading in figures. Nobody else sees it."""
	# books in their Library now
	library: int
	# started and not finished
	reading: int
	finished: int
	# books added in each of the last 12 months, oldest first
	months: list[ReadingMonth]
	# their Library's genres, the most books first
	genres: list[ReadingGenre]
	# how they rate, in the bands a book's summary uses
	ratings: RatingSummary
	# the books they've started, last read first, at most 100
	books: list[ReadingBook]
