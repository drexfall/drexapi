from datetime import date
from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard
from api.bookd.schemas.continue_card import ContinueCard
from api.bookd.schemas.my_reviews import MyReview
from api.bookd.schemas.reviewer import Reviewer


# --- profile ---


class ProfileIn(CamelModel):
	"""PUT /me/profile. Making it public needs a confirmed 18+: send birthDate the first time
	(only the confirmation is kept, not the date)."""
	public: bool
	birth_date: date | None = None


class AuthorIn(CamelModel):
	"""POST /me/author turns author mode on (birthDate the first time, as for a public profile);
	PATCH /me/author changes the details. An empty pen name means their profile name."""
	pen_name: str = Field(default="", max_length=200)
	bio: str = Field(default="", max_length=2000)
	links: list[str] = Field(default=[], max_length=10)
	birth_date: date | None = None


class AuthorSection(CamelModel):
	"""The author part of a profile, with author mode on."""
	enabled: bool
	pen_name: str
	bio: str
	links: list[str]
	since: str | None
	followers: int
	snippets: int
	# the viewer follows them
	following: bool
	# they blocked the viewer: no following or commenting
	blocked: bool


class ReaderSection(CamelModel):
	library: list[BookCard]
	library_count: int
	reading_now: list[ContinueCard]
	reviews: list[MyReview]
	review_count: int


class MemberSocial(CamelModel):
	"""A member's follow counts and the viewer's ties to them: on profiles, and from PUT / DELETE
	/members/{username}/follow."""
	followers: int
	following: int
	snippets: int
	# the viewer follows them
	is_following: bool
	# the viewer blocked them
	blocked: bool
	# they blocked the viewer
	blocked_you: bool
	# a family child: only their family sees them
	child: bool


class PublicProfile(CamelModel):
	"""GET /profiles/{username}: for viewers who can see the member, once they've posted, made
	their profile public or turned on author mode, or for the member themselves. `reader` only when
	public (or theirs); `author` with author mode."""
	person: Reviewer
	is_me: bool
	joined_at: str
	profile_public: bool
	reader: ReaderSection | None
	author: AuthorSection | None
	social: MemberSocial


class PersonRow(Reviewer):
	pen_name: str | None = None
	since: str


class People(CamelModel):
	total: int | None
	people: list[PersonRow]
	next_offset: int | None


# --- snippets ---


SnippetKind = Literal["post", "reading", "published"]
Reaction = Literal["like", "dislike"]


class SnippetAuthor(Reviewer):
	# their pen name, for members with author mode on
	pen_name: str | None = None


class Snippet(CamelModel):
	"""A post of up to 512 characters, or a status bookd wrote for the member: "reading" (they
	started a book) or "published" (their book went into the catalog). A status has empty text and
	a book; the app writes the sentence."""
	id: str
	kind: SnippetKind = "post"
	text: str
	# what the author is working on, in their words (older posts)
	working_title: str | None = None
	# a catalog book the snippet is about, while it's in the catalog
	book: BookCard | None
	comments_open: bool
	comment_count: int
	like_count: int = 0
	dislike_count: int = 0
	# the viewer's reaction
	reaction: Reaction | None = None
	# the viewer liked it (older builds read this)
	liked: bool = False
	created_at: str
	edited_at: str | None
	author: SnippetAuthor
	mine: bool


# The limits here are loose: the 512 limit runs on the cleaned text (trailing spaces gone, \r\n made
# \n) and counts code points.


class SnippetIn(CamelModel):
	text: str = Field(max_length=2000)
	working_title: str = Field(default="", max_length=400)
	book: str | None = Field(default=None, max_length=120)
	comments_open: bool = True


class SnippetPatch(CamelModel):
	text: str | None = Field(default=None, max_length=2000)
	working_title: str | None = Field(default=None, max_length=400)
	comments_open: bool | None = None


class Snippets(CamelModel):
	snippets: list[Snippet]
	next_offset: int | None


class LikeState(CamelModel):
	"""PUT / DELETE /books/{slug}/like, and /snippets/{sid}/like for older builds."""
	liked: bool
	likes: int


class ReactionIn(CamelModel):
	"""PUT /snippets/{sid}/reaction. null takes the reaction back."""
	value: Reaction | None


class ReactionState(CamelModel):
	reaction: Reaction | None
	like_count: int
	dislike_count: int


class LikedBook(BookCard):
	liked_at: str


class LikedBooks(CamelModel):
	"""GET /me/likes/books, newest like first."""
	books: list[LikedBook]
	next_offset: int | None


class Feed(CamelModel):
	"""GET /feed, newest first. Pass nextBefore as `before`."""
	snippets: list[Snippet]
	next_before: str | None
	# following: the people the viewer follows, and the viewer; everyone: every snippet they can see
	scope: Literal["following", "everyone"]


# --- comments ---


class Comment(CamelModel):
	id: str
	text: str
	created_at: str
	commenter: Reviewer
	mine: bool
	# the viewer wrote it or wrote the snippet
	can_delete: bool


class CommentIn(CamelModel):
	# loose, like SnippetIn: the 512 limit counts after cleaning
	text: str = Field(max_length=2000)


class Comments(CamelModel):
	comments: list[Comment]
	next_offset: int | None
	# new comments are accepted (the author allows them and comments aren't paused)
	comments_open: bool


# --- reports ---

ReportKind = Literal["snippet", "comment", "profile", "book"]
# danger_person: dangerous for an individual; danger_children: dangerous for children; copyright:
# a book in copyright that shouldn't be on bookd. A book takes only those three.
ReportReason = Literal[
	"danger_person", "danger_children", "copyright",
	"spam", "harassment", "sexual", "hate", "violence", "self_harm", "impersonation", "other",
]


class ReportIn(CamelModel):
	"""POST /reports. target: the snippet or comment id, the profile's username, or the book's slug."""
	kind: ReportKind
	target: str = Field(max_length=200)
	reason: ReportReason
	note: str = Field(default="", max_length=4000)


class ReportedContent(CamelModel):
	text: str
	by: Reviewer
	removed: bool


class AdminReport(CamelModel):
	id: str
	kind: ReportKind
	target: str
	reason: ReportReason
	note: str
	status: Literal["open", "removed", "dismissed"]
	created_at: str
	resolved_at: str | None
	# what was reported, as it is now; null once deleted
	content: ReportedContent | None = None


class AdminReports(CamelModel):
	total: int
	open: int
	reports: list[AdminReport]
	next_offset: int | None


class ReportResolveIn(CamelModel):
	"""remove: take the content down (for a profile: author mode off, profile private and the member
	suspended) and close every open report of it; dismiss: close this report."""
	action: Literal["remove", "dismiss"]


class MemberSuspension(CamelModel):
	"""POST / DELETE /admin/members/{username}/suspend. A suspended member can't post, comment or
	follow, and nobody sees their snippets or comments. It outlasts deleting their account."""
	username: str
	suspended: bool
	suspended_at: str | None


class SocialSettings(CamelModel):
	# off: no feed, snippets, comments, reactions or follows for anyone (403 feed_off); nothing is deleted
	feed_enabled: bool
	# off pauses new comments everywhere
	comments_enabled: bool
	# on: the web app's nav shows the width button (pages in the centred column, or the window's full width)
	layout_toggle_enabled: bool
	# off (the default): no recorded audiobooks for anyone; read-aloud stays
	narration_enabled: bool
	# off (the default): no Marketplace, no prices, and no managers or asking first in a Duo or Family
	marketplace_enabled: bool
	# what a book without a price of its own costs in the Marketplace, in paise
	book_price: int
	# off (the default): no author's book earns, and none is for sale
	author_earnings_enabled: bool
	# an author's part of a sale, in percent
	author_share: int
	# what a view pays the author of a book that's paid by the view, in paise
	view_rate: int
	# what an author has to be owed before they're on the list to pay, in paise
	payout_min: int


class SocialSettingsIn(CamelModel):
	feed_enabled: bool | None = None
	comments_enabled: bool | None = None
	layout_toggle_enabled: bool | None = None
	narration_enabled: bool | None = None
	marketplace_enabled: bool | None = None
	book_price: int | None = None
	author_earnings_enabled: bool | None = None
	author_share: int | None = None
	view_rate: int | None = None
	payout_min: int | None = None


class Features(CamelModel):
	"""GET /features: the admins' switches the app needs, signed in or not."""
	feed_enabled: bool
	# off by default: no width button, and every page fits the centred column
	layout_toggle_enabled: bool
	# off by default: books come without their recorded audiobooks
	narration_enabled: bool
	# off by default: no Marketplace
	marketplace_enabled: bool
	# off by default: authors can't earn from their books
	author_earnings_enabled: bool


# --- year in review ---


class Count(CamelModel):
	name: str
	n: int


class LanguageCount(CamelModel):
	code: str
	name: str
	n: int


class YearInReview(CamelModel):
	"""A calendar year of reading. A book counts in the year it was last read in; words are
	estimated from how far through each book the member got."""
	year: int
	books_read: int
	books_finished: int
	words_read: int
	reviews_written: int
	average_rating: float | None
	library_added: int
	top_genres: list[Count]
	top_authors: list[Count]
	languages: list[LanguageCount]
	books: list[ContinueCard]
