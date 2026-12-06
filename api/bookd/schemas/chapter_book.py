from api.bookd.schemas.base import CamelModel


class ChapterBook(CamelModel):
	slug: str
	title: str
	author: str
	chapter_count: int
	language: str = "en"
