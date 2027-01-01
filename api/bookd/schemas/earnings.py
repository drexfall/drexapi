"""What authors earn (/bookd/studio/earnings), and the admins paying them (/bookd/admin/earnings). Amounts
are in paise."""

from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel

How = Literal["price", "views"]


class EarningCriteria(CamelModel):
	"""What an author needs before any of their books can earn. `met` is all of it. Each book also has to be
	published, and not switched off by an admin."""
	adult: bool
	# books readers can open now, and how many it takes
	published: int
	published_needed: int
	joined_at: str
	# how old their account has to be, and when it is
	months_needed: int
	old_enough_at: str
	old_enough: bool
	met: bool


class EarningSums(CamelModel):
	# copies sold, and the author's share of them
	sales: int
	sales_amount: int
	views: int
	views_amount: int


class EarningMonth(EarningSums):
	# "2026-12"
	month: str


class EarningBook(EarningSums):
	id: str
	title: str
	cover_url: str | None
	# readers can open it now
	live: bool
	# an admin switched it off
	taken_down: bool
	# its author deleted it; what it earned stays
	deleted: bool
	# null: it earns nothing
	how: How | None
	price: int | None
	# it has chapters past the free ones, where views count
	long_enough: bool
	# what it earned in each of the months above it, in the same order
	months: list[int]


class StudioEarnings(CamelModel):
	"""GET /studio/earnings."""
	# the admins' switch. Off: nothing new is earned, and what's owed stays owed
	enabled: bool
	# a price can only be set while the Marketplace is open
	market_open: bool
	currency: str
	# the author's part of a sale, in percent
	share: int
	view_rate: int
	# bookd pays out from this much
	payout_min: int
	price_min: int
	price_max: int
	# views count past these
	free_chapters: int
	criteria: EarningCriteria
	# earned less paid
	owed: int
	earned: int
	# the part of `earned` that is corrections, which no month or book has: below zero after a refund
	corrected: int
	paid: int
	# the last 12, oldest first
	months: list[EarningMonth]
	books: list[EarningBook]


class EarningIn(CamelModel):
	"""How a book earns; null stops it. `price` goes with how: price."""
	how: How | None
	price: int | None = None


class StatementLine(CamelModel):
	id: str
	# sale: one book bought. views: a book's views in one month. payout: bookd paid the author.
	# correction: bookd put the balance right
	kind: Literal["sale", "views", "payout", "correction"]
	at: str
	month: str
	title: str | None = None
	n: int | None = None
	# a sale's price, and the author's percent of it when it was bought
	price: int | None = None
	share: int | None = None
	# below zero for what was paid out or taken back
	amount: int
	note: str | None = None
	# which admin wrote it down: for the admin panel only
	by: str | None = None


class Statement(CamelModel):
	total: int
	currency: str
	lines: list[StatementLine]


class AdminAuthor(CamelModel):
	# the member's id, as in /admin/members
	id: str
	name: str | None
	username: str | None
	email: str | None
	suspended: bool
	owed: int
	earned: int
	corrected: int
	paid: int


class AdminAuthors(CamelModel):
	total: int
	currency: str
	payout_min: int
	authors: list[AdminAuthor]


class AdminAuthorDetail(AdminAuthor):
	currency: str
	payout_min: int
	criteria: EarningCriteria
	months: list[EarningMonth]
	books: list[EarningBook]


class EarningEntryIn(CamelModel):
	"""payout: `amount` was sent to the author. correction: the balance moves by `amount`, up or down."""
	kind: Literal["payout", "correction"]
	amount: int
	note: str = Field(min_length=1, max_length=200)
	# made by the app for this entry, so one that's sent twice is written once
	key: str = Field(min_length=8, max_length=64)
