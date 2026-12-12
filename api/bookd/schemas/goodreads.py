from pydantic import Field

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard


class GoodreadsImportIn(CamelModel):
	"""POST /me/import/goodreads. `csv` is the file Goodreads' Export Library makes."""
	csv: str = Field(min_length=1, max_length=20_000_000)
	# true: only report what would happen
	dry_run: bool = True
	# shelves whose books are saved to the Library; null for every shelf
	shelves: list[str] | None = None
	# replace reviews the member already wrote here with the Goodreads ones
	overwrite: bool = False


class GoodreadsShelf(CamelModel):
	name: str
	rows: int
	# of those, books found in the catalog
	matched: int


class GoodreadsMatch(CamelModel):
	book: BookCard
	goodreads_title: str
	# their Goodreads stars as bookd's percent (1 star = 20%)
	rating: int | None
	has_review: bool
	shelves: list[str]


class GoodreadsUnmatched(CamelModel):
	title: str
	author: str
	shelf: str


class GoodreadsApplied(CamelModel):
	reviews_added: int
	# already reviewed here, so left alone (overwrite was off)
	reviews_kept: int
	# books added to the library (the same as added, for older app builds)
	library_added: int
	reading_added: int
	# shelved books added to the library, and the ones left out because this month's books ran out
	added: int = 0
	skipped: int = 0


class GoodreadsReport(CamelModel):
	rows: int
	matched_count: int
	unmatched_count: int
	# matched books with a rating, and with review text
	ratings: int
	reviews: int
	shelves: list[GoodreadsShelf]
	# the first 1,000 matched and 300 unmatched rows; the counts cover them all
	matched: list[GoodreadsMatch]
	unmatched: list[GoodreadsUnmatched]
	# Shelved books in the order they're added (currently-reading, then read, then the rest): the
	# ones that fit in this month's books (or are in the library already), and the ones that don't.
	# The first 1,000 of each.
	fits: list[GoodreadsMatch] = []
	over: list[GoodreadsMatch] = []
	# what the import did; null for a dry run
	applied: GoodreadsApplied | None
