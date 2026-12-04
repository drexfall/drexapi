from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard


class CatalogRow(CamelModel):
	id: str
	title: str
	books: list[BookCard]
