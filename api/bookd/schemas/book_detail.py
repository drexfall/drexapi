from api.bookd.schemas.book_card import BookCard
from api.bookd.schemas.chapter_summary import ChapterSummary
from api.bookd.schemas.narration import Narration
from api.bookd.schemas.progress import Progress
from api.bookd.schemas.rating_summary import RatingSummary


class BookDetail(BookCard):
	description: str
	chapters: list[ChapterSummary]
	narration: Narration
	in_my_list: bool
	unlocked: bool
	progress: Progress | None
	# star ratings from every reader; absent from older API builds
	rating: RatingSummary | None = None
	# the copyright line of a book published by a bookd author ("© 2026 Pen Name. All rights
	# reserved."); null for the public-domain catalog
	rights: str | None = None
	# a bookd author's username, for their profile; null for the public-domain catalog
	author_username: str | None = None
