from api.bookd.schemas.book_card import BookCard
from api.bookd.schemas.progress import Progress


class ContinueCard(BookCard):
	progress: Progress
