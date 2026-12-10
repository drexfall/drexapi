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


class PublicProfile(CamelModel):
	"""GET /profiles/{username}: shown when the member made their profile public, turned on
	author mode, or is the viewer. `reader` only when public (or theirs); `author` with author mode."""
	person: Reviewer
	is_me: bool
	joined_at: str
	profile_public: bool
	reader: ReaderSection | None
	author: AuthorSection | None


class PersonRow(Reviewer):
	pen_name: str | None = None
	since: str


class People(CamelModel):
	total: int | None
	people: list[PersonRow]
	next_offset: int | None


# --- snippets ---


class SnippetAuthor(Reviewer):
	pen_name: str


class Snippet(CamelModel):
	id: str
	text: str
	# what the author is working on, in their words
	working_title: str | None
	# a catalog book the snippet is about, if any
	book: BookCard | None
	comments_open: bool
	comment_count: int
	created_at: str
	edited_at: str | None
	author: SnippetAuthor
	mine: bool


class SnippetIn(CamelModel):
	text: str = Field(max_length=4000)
	working_title: str = Field(default="", max_length=400)
	book: str | None = Field(default=None, max_length=120)
	comments_open: bool = True


class SnippetPatch(CamelModel):
	text: str | None = Field(default=None, max_length=4000)
	working_title: str | None = Field(default=None, max_length=400)
	comments_open: bool | None = None


class Snippets(CamelModel):
	snippets: list[Snippet]
	next_offset: int | None


class Feed(CamelModel):
	"""GET /feed: snippets from followed authors, newest first. Pass nextBefore as `before`."""
	snippets: list[Snippet]
	next_before: str | None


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
	text: str = Field(max_length=4000)


class Comments(CamelModel):
	comments: list[Comment]
	next_offset: int | None
	# new comments are accepted (the author allows them and comments aren't paused)
	comments_open: bool


# --- reports ---

ReportKind = Literal["snippet", "comment", "profile"]
ReportReason = Literal["spam", "harassment", "sexual", "hate", "violence", "self_harm", "impersonation", "other"]


class ReportIn(CamelModel):
	"""POST /reports. target: the snippet or comment id, or the profile's username."""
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
	"""remove: take the content down (for a profile: author mode off and profile private) and close
	every open report of it; dismiss: close this report."""
	action: Literal["remove", "dismiss"]


class SocialSettings(CamelModel):
	# off pauses new comments everywhere
	comments_enabled: bool


class SocialSettingsIn(CamelModel):
	comments_enabled: bool | None = None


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
