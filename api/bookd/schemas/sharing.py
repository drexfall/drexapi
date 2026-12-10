from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard
from api.bookd.schemas.reviewer import Reviewer


class LendIn(CamelModel):
	book: str = Field(max_length=120)


class Lend(CamelModel):
	"""A book lent with a link. open: waiting to be claimed; active: claimed and open for the
	claimer until expiresAt; lapsed: nobody claimed it in time; ended: its time ran out."""
	id: str
	book: BookCard | None
	lender: Reviewer
	status: Literal["open", "active", "lapsed", "ended"]
	created_at: str
	claim_by: str
	claimed_at: str | None
	expires_at: str | None
	# the viewer made it
	mine: bool
	# the viewer claimed it
	yours: bool
	# who claimed it: shown to the lender only
	recipient: Reviewer | None = None


class Lends(CamelModel):
	"""GET /me/lends: the member's lends, newest first, and on the first page the books lent to them."""
	lends: list[Lend]
	received: list[Lend]
	used: int
	allowed: int
	next_offset: int | None


class FamilyMember(Reviewer):
	id: str
	joined_at: str | None


class Family(CamelModel):
	"""The member's family. owner: they pay for Family Gold (code and members shown);
	member: they belong to someone's; none: neither."""
	role: Literal["owner", "member", "none"]
	# the payer's plan lasts, so members get Gold
	active: bool
	# the invite code (owner only)
	code: str | None
	# people the plan covers, the payer included
	seats: int
	owner: Reviewer | None
	members: list[FamilyMember]
	joined_at: str | None


class FamilyJoinIn(CamelModel):
	code: str = Field(min_length=4, max_length=16)
