from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.chapter_book import ChapterBook


class ChapterContent(CamelModel):
	book: ChapterBook
	idx: int
	title: str
	paragraphs: list[str]
