from api.bookd.schemas.base import CamelModel


class BookCard(CamelModel):
	slug: str
	title: str
	author: str
	cover_url: str | None
	year: int | None
	genres: list[str]
	has_narration: bool
