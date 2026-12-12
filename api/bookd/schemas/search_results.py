from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard


class SearchResults(CamelModel):
	results: list[BookCard]
	next_offset: int | None = None
