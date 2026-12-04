from api.bookd.schemas.book_card import BookCard
from api.bookd.schemas.chapter_summary import ChapterSummary
from api.bookd.schemas.narration import Narration
from api.bookd.schemas.progress import Progress


class BookDetail(BookCard):
	description: str
	chapters: list[ChapterSummary]
	narration: Narration
	in_my_list: bool
	unlocked: bool
	progress: Progress | None
