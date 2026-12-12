from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard


class GeoRule(CamelModel):
	"""block: hidden in these countries. allow: shown only in them. No countries: no rule."""
	mode: Literal["block", "allow"] = "block"
	countries: list[str] = Field(default=[], max_length=250)


class AdminBook(BookCard):
	enabled: bool
	geo: GeoRule
	tags_edited: bool
	source: str | None = None
	views: int = 0
	downloads: int = 0


class AdminBooks(CamelModel):
	total: int
	books: list[AdminBook]
	next_offset: int | None


class AdminBookPatch(CamelModel):
	"""Only the fields given change."""
	enabled: bool | None = None
	geo: GeoRule | None = None
	tags: list[str] | None = Field(default=None, max_length=12)


class AdminMember(CamelModel):
	id: str
	email: str | None
	username: str | None
	name: str | None
	# their stored plan, lapsed or not, in v2 ids
	tier: str
	family: bool = False
	# a moderator suspended them: they can't post or comment
	suspended: bool = False
	joined_at: str
	last_read_at: str | None
	library: int
	reviews: int


class AdminMembers(CamelModel):
	total: int
	members: list[AdminMember]
	next_offset: int | None


class Count(CamelModel):
	name: str
	n: int


class BookCount(CamelModel):
	slug: str
	title: str
	author: str
	n: int


class TierCount(CamelModel):
	tier: str
	# the plan covers a family: counted apart from the same tier for one
	family: bool = False
	name: str
	n: int


class Day(CamelModel):
	day: str
	views: int
	reads: int
	downloads: int
	genre_clicks: int
	searches: int
	active_readers: int
	signups: int


class Totals(CamelModel):
	members: int
	paid_members: int
	# distinct readers who shared usage in the period
	active_readers: int
	reviews: int
	books: int
	books_disabled: int
	books_geo_limited: int
	views: int
	downloads: int
	new_messages: int


class AdminStats(CamelModel):
	"""GET /admin/stats?days=. Counts from usage events cover only readers who agreed to share
	usage; members, plans and reviews cover everyone."""
	days: int
	totals: Totals
	members_by_tier: list[TierCount]
	series: list[Day]
	top_books: list[BookCount]
	top_downloads: list[BookCount]
	top_genres: list[Count]
	top_tags: list[Count]
	countries: list[Count]
	platforms: list[Count]
