from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel


class EventIn(CamelModel):
	type: Literal["book_view", "read", "download", "share", "genre_click", "tag_view", "search"]
	book: str | None = Field(default=None, max_length=120)
	genre: str | None = Field(default=None, max_length=40)
	tag: str | None = Field(default=None, max_length=60)


class EventsIn(CamelModel):
	"""POST /events: usage the reader agreed to share. Ignored when the browser sends DNT or GPC."""
	platform: Literal["web", "ios", "android"]
	events: list[EventIn] = Field(min_length=1, max_length=50)
