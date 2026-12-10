from api.bookd.schemas.base import CamelModel


class BookCard(CamelModel):
	slug: str
	title: str
	author: str
	cover_url: str | None
	year: int | None
	genres: list[str]
	has_narration: bool
	# BCP-47 code of the book's text ("hi", "bn", "fr"); the app picks fonts, direction and voice by it.
	language: str = "en"
	# what the book is about: its genres plus subjects ("Vampires", "Epistolary"); search and the
	# tag pages use them, and readers can rate a book on each
	tags: list[str] = []
