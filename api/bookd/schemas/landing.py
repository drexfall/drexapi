from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard


class LandingWall(CamelModel):
	# Under /bookd, like every URL here.
	url: str
	cols: int
	rows: int
	# One cover's size in the picture, in pixels, and the gap between covers (half of it at the edges).
	cover_width: int
	cover_height: int
	gap: int


class LandingStrips(CamelModel):
	# One picture per strip, each a row of `covers` covers.
	urls: list[str]
	covers: int
	cover_width: int
	cover_height: int
	gap: int


class LandingShelf(CamelModel):
	url: str
	covers: int
	cover_width: int
	cover_height: int
	gap: int
	# The book of each cover in the picture, in order.
	books: list[BookCard]


class LandingCovers(CamelModel):
	"""The landing page's pictures of covers (application/bookd/landing_covers.py)."""

	# Changes when the pictures do.
	version: str
	wall: LandingWall
	strips: LandingStrips
	shelf: LandingShelf
