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
	# its author took it out of the catalog, and only they can put it back
	withdrawn: bool = False
	# out of the catalog, but whoever bought it can still open it
	kept: bool = False
	geo: GeoRule
	tags_edited: bool
	source: str | None = None
	# its own price in the Marketplace, in paise; null for the usual one (SocialSettings.book_price), or for
	# a book by one of bookd's authors, that it isn't for sale
	price: int | None = None
	# published from the studio: its author decides how it earns, and so what it costs
	by_author: bool = False
	earns: Literal["price", "views"] | None = None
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
	# paise; null: back to the usual price
	price: int | None = None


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


class MemberBook(CamelModel):
	slug: str
	title: str


class MemberReports(CamelModel):
	open: int
	removed: int
	dismissed: int


class AdminMemberDetail(AdminMember):
	"""GET /admin/members/{id}. What they read, what's in their library and their drafts stay
	theirs: none of it is here."""
	suspended_at: str | None
	deactivated_at: str | None
	term: str | None
	renews_at: str | None
	auto_renew: bool
	# books they added this month, and how many their plan gives; null for no limit
	adds_used: int
	adds_allowed: int | None
	profile_public: bool
	# set while author mode is on
	pen_name: str | None
	snippets: int
	followers: int
	following: int
	# books of theirs readers can open now
	books: list[MemberBook]
	# reports about their profile, snippets, comments and books
	reports: MemberReports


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


class AdminCounts(CamelModel):
	"""GET /admin/counts: what waits for an admin."""
	review: int
	reports: int
	messages: int
	# authors owed enough to be paid
	payouts: int


class HourCount(CamelModel):
	# 0 is Monday
	weekday: int
	hour: int
	n: int


class PeriodTotals(CamelModel):
	active_readers: int
	signups: int
	views: int
	reads: int
	downloads: int
	searches: int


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
	reads: int
	downloads: int
	searches: int
	signups: int
	new_messages: int
	in_review: int
	open_reports: int


class AdminStats(CamelModel):
	"""GET /admin/stats?days=. Counts from usage events cover only readers who agreed to share
	usage; members, plans and reviews cover everyone."""
	days: int
	totals: Totals
	# the same figures for the period before; null when events that old are already deleted
	previous: PeriodTotals | None
	members_by_tier: list[TierCount]
	series: list[Day]
	# the period before, day by day, in step with `series`; empty without one
	previous_series: list[Day]
	# readers by how many days of the period they came
	frequency: list[Count]
	# books opened and read by hour of the week, on the clock `utcOffset` asked for; empty hours left out
	hours: list[HourCount]
	top_books: list[BookCount]
	top_downloads: list[BookCount]
	top_genres: list[Count]
	top_tags: list[Count]
	countries: list[Count]
	platforms: list[Count]


class BookDay(CamelModel):
	day: str
	views: int
	reads: int
	downloads: int
	shares: int
	readers: int


class BookTotals(CamelModel):
	views: int
	reads: int
	downloads: int
	shares: int
	readers: int


class BookRatings(CamelModel):
	"""All time: how many, their mean (0-100), and their count in ten bands (0-9 ... 90-100)."""
	count: int
	average: float | None
	histogram: list[int]


class AdminBookStats(CamelModel):
	"""GET /admin/books/{slug}/stats?days=, from readers who share usage."""
	slug: str
	days: int
	totals: BookTotals
	previous: BookTotals | None
	series: list[BookDay]
	countries: list[Count]
	platforms: list[Count]
	ratings: BookRatings


class LogEntry(CamelModel):
	at: str
	# e.g. book_off, report_removed, member_suspended, setting_on
	action: str
	by: str
	target_type: str
	target: str
	# the target's name when it happened
	label: str
	detail: str


class AdminLog(CamelModel):
	total: int
	entries: list[LogEntry]
	next_offset: int | None
