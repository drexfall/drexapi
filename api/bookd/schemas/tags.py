from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard


class Tag(CamelModel):
	slug: str
	name: str
	# books with this tag
	count: int


class Tags(CamelModel):
	"""GET /tags: the tags with the most books."""
	tags: list[Tag]


class TagBooks(CamelModel):
	"""GET /tags/:slug: books with a tag, a page at a time."""
	slug: str
	name: str
	total: int
	books: list[BookCard]
	next_offset: int | None
