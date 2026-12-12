from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard


class CatalogRow(CamelModel):
	"""A home row, or a page of one (GET /catalog/rows/:id)."""
	id: str
	title: str
	books: list[BookCard]
	# Books in the whole row, and where its next page starts (None at the end).
	total: int = 0
	next_offset: int | None = None
