from typing import Any

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.chapter_book import ChapterBook
from api.bookd.schemas.look import Look
from api.bookd.schemas.paper import Paper


class ChapterContent(CamelModel):
	book: ChapterBook
	idx: int
	title: str
	paragraphs: list[str]
	# books written in the studio with formatting: one entry per paragraph, null for a plain one
	# (domain.bookd.chapter_format); null for plain text
	format: list[dict[str, Any] | None] | None = None
	# the chapter's own paper, over the book's (book.paper); null to follow the book, kind "plain"
	# for plain pages
	paper: Paper | None = None
	# the chapter's own fonts and text colour, over the book's (book.look); a field left null follows it
	look: Look | None = None
