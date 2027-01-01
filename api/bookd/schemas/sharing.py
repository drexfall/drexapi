from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard
from api.bookd.schemas.reviewer import Reviewer


class LendIn(CamelModel):
	book: str = Field(max_length=120)


class Lend(CamelModel):
	"""A book lent with a link, from before lending ended. open: waiting to be claimed (it can't be
	now); active: claimed and open for the claimer until expiresAt; lapsed: nobody claimed it in
	time; ended: its time ran out."""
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
	"""The member's lends and the books lent to them. GET /me/lends answers 410 now that lending has ended."""
	lends: list[Lend]
	received: list[Lend]
	used: int
	allowed: int
	next_offset: int | None


class ChildControls(CamelModel):
	"""What a family child may do, as the family's owner set it. Children have no feed, so feed and
	post are always false; they stay for the app."""
	feed: bool = False
	post: bool = False
	# the books they add wait for the owner's approval
	approve_adds: bool


class FamilyMember(Reviewer):
	id: str
	# a manager answers members' asks and gets books for them; always member while the Marketplace is off
	role: Literal["manager", "member"] = "member"
	joined_at: str | None
	child: bool = False
	# a child's switches; null for anyone else
	controls: ChildControls | None = None
	# confirmed 18+, so the owner can't mark them a child
	adult: bool = False


# How a group's members get its books: they ask first, they add them by themselves, or only whoever runs the
# group adds them.
MemberBooks = Literal["ask", "add", "off"]
Rank = Literal["admin", "manager", "member"]


class Family(CamelModel):
	"""The member's family. owner: their plan has the family flag (code and members shown);
	member: they belong to someone's; none: neither."""
	role: Literal["owner", "member", "none"]
	# the owner is its admin; null outside a group
	rank: Rank | None = None
	# as the admin chose; null outside a group and while the Marketplace is off
	member_books: MemberBooks | None = None
	# a Duo (two adults, no child accounts) or a Family
	kind: Literal["family", "duo"] = "family"
	# the owner's plan still has the family flag, so the family stands
	active: bool
	# the invite code (owner only)
	code: str | None
	# people the family can hold, the owner included
	seats: int
	owner: Reviewer | None
	# everyone but the owner, for the owner; the members under them, for a manager; empty for a member
	members: list[FamilyMember]
	joined_at: str | None
	# asks for books waiting on the owner or a manager; 0 for a member
	requests: int = 0


class FamilyJoinIn(CamelModel):
	code: str = Field(min_length=4, max_length=16)


class FamilyPatch(CamelModel):
	"""PATCH /me/family, by the group's admin."""
	member_books: MemberBooks


class FamilyMemberPatch(CamelModel):
	"""PATCH /me/family/members/{mid}, by the family's owner. Marking a member as a child starts
	them with the feed and posting off and approval on; switches sent with it apply after that."""
	child: bool | None = None
	feed: bool | None = None
	post: bool | None = None
	approve_adds: bool | None = None
	role: Literal["manager", "member"] | None = None


class AddRequestChild(Reviewer):
	# their member id, as on FamilyMember
	id: str


class AddRequest(CamelModel):
	"""An ask to add a book, from `child`: a child, or any member who has to ask first. It lapses after
	30 days without an answer."""
	id: str
	child: AddRequestChild
	book: BookCard
	# what buying it costs, once the month's books are used up; None when it isn't for sale, or while the
	# Marketplace is off
	price: int | None = None
	created_at: str


class AddRequests(CamelModel):
	"""GET /me/family/requests, and what approve and deny leave: the asks waiting on the owner or a
	manager, newest first."""
	requests: list[AddRequest]


# --- shared books (Duo and Family) ---


class ShareState(CamelModel):
	"""PUT/DELETE /me/shelf/{slug}: where a book stands on the shared shelf for the member."""
	# they're in a Duo or Family with someone else, and the book is in their Library
	shareable: bool
	shared_by_me: bool
	# someone else in the group shares it with them
	shared_by: Reviewer | None = None


class SharedBook(CamelModel):
	book: BookCard
	shared_by: Reviewer


class Shelf(CamelModel):
	"""GET /me/shelf: books the member shares with their Duo or Family, and books others in it
	share with them (that aren't in their own Library). Both empty outside a Duo or Family."""
	mine: list[BookCard]
	shared: list[SharedBook]

