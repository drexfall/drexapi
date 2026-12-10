from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.paper import Paper


class ChapterBook(CamelModel):
	slug: str
	title: str
	author: str
	chapter_count: int
	language: str = "en"
	# the page background its author chose; null for plain pages
	paper: Paper | None = None
