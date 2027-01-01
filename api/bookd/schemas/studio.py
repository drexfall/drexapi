"""The author studio (/bookd/studio) and the admins' review queue (/bookd/admin/manuscripts)."""

from typing import Any, Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.look import Highlight, Ink, Look
from api.bookd.schemas.paper import Paper, PaperIn

ManuscriptStatus = Literal["draft", "in_review", "changes_requested", "published"]


class ManuscriptStats(CamelModel):
	"""The live version's last 30 days (from readers who share usage), and its ratings."""
	views: int
	reads: int
	downloads: int
	rating: float | None
	ratings: int


class ManuscriptCard(CamelModel):
	id: str
	title: str
	cover_url: str | None
	status: ManuscriptStatus
	# a version is in the catalog and readers can open it
	live: bool
	# an admin switched the published book off
	taken_down: bool
	# the live version's catalog slug
	slug: str | None
	# edited since the live version was approved
	changed_since_publish: bool
	# why the admins sent it back (changes_requested)
	review_note: str | None
	chapter_count: int
	words: int
	genres: list[str]
	language: str
	created_at: str
	updated_at: str
	submitted_at: str | None
	published_at: str | None
	stats: ManuscriptStats | None = None


class ChapterMeta(CamelModel):
	id: str
	idx: int
	title: str
	words: int
	updated_at: str
	# the chapter's own paper; null to follow the book's, kind "plain" for plain pages
	paper: Paper | None = None
	# the chapter's own fonts and text colour; null, or a field left null, to follow the book's
	look: Look | None = None
	# the words the author means it to reach; null for none. The author's own, never published
	target: int | None = None


class ChecklistItem(CamelModel):
	key: str
	label: str
	done: bool
	optional: bool = False


class Manuscript(ManuscriptCard):
	description: str
	tags: list[str]
	year: int | None
	# the page background readers see; null for plain pages
	paper: Paper | None = None
	# the fonts and text colour readers see; null for bookd's own
	look: Look | None = None
	chapters: list[ChapterMeta]
	# what's left before it can go to review
	checklist: list[ChecklistItem]


class Chapter(ChapterMeta):
	paragraphs: list[str]
	# one entry per paragraph, null for a plain one; null for a plain chapter (ParagraphFormatIn's shape)
	format: list[dict[str, Any] | None] | None = None
	# false while the book is in review
	editable: bool


class LanguageOption(CamelModel):
	code: str
	name: str
	own_name: str


class StudioOptions(CamelModel):
	genres: list[str]
	languages: list[LanguageOption]
	genres_max: int
	description_min: int
	cover_bytes_max: int
	# largest picture (illustration, page background) an author can upload
	image_bytes_max: int
	chapters_max: int


class StudioTotals(CamelModel):
	books: int
	live: int
	in_review: int
	words: int
	views: int
	reads: int
	followers: int


class StudioDay(CamelModel):
	day: str
	views: int
	reads: int
	# distinct signed-in readers with any activity on the author's books that day
	readers: int


class StudioCountry(CamelModel):
	code: str
	n: int


class StudioActivity(CamelModel):
	"""Readers' activity on the author's published books over `stats_days`, from readers who share usage."""
	series: list[StudioDay]
	# distinct signed-in readers across the whole window
	readers: int
	# where the books were opened (opens and reads), largest first; smaller countries are in `elsewhere`
	countries: list[StudioCountry]
	elsewhere: int


class Studio(CamelModel):
	"""GET /studio: the author's books, newest edits first, with totals across them."""
	manuscripts: list[ManuscriptCard]
	totals: StudioTotals
	stats_days: int
	activity: StudioActivity
	options: StudioOptions
	# the author has an Earnings page: authors can earn now, or this one has
	earnings: bool


class InsightPoint(CamelModel):
	# YYYY-MM-DD: the day, or the Monday starting the week when the insights are weekly
	day: str
	views: int
	reads: int
	downloads: int
	shares: int
	# distinct signed-in readers active that day (or week)
	readers: int


class InsightBook(CamelModel):
	id: str
	title: str
	# readers can open it; a book never published has only zeros
	live: bool
	views: int
	reads: int
	downloads: int
	shares: int
	readers: int
	rating: float | None
	ratings: int


class InsightTotals(CamelModel):
	views: int
	reads: int
	downloads: int
	shares: int
	readers: int
	# all time, 0-100
	rating: float | None
	ratings: int
	# all time
	followers: int


class InsightPlatform(CamelModel):
	name: Literal["web", "ios", "android"]
	n: int


class InsightRatings(CamelModel):
	"""All time: how many ratings, their mean (0-100), and their count in ten bands (0-9 ... 90-100)."""
	count: int
	average: float | None
	histogram: list[int]


class StudioInsights(CamelModel):
	"""GET /studio/insights: readers' activity over `days`, across the author's books or on `book`.
	Every figure is there even when it is 0."""
	days: int
	book: str | None
	weekly: bool
	totals: InsightTotals
	series: list[InsightPoint]
	books: list[InsightBook]
	countries: list[StudioCountry]
	elsewhere: int
	platforms: list[InsightPlatform]
	ratings: InsightRatings


# --- input ---


class ImageRefIn(CamelModel):
	"""An illustration's picture: one uploaded to the book. Its size is taken from the upload."""
	src: str = Field(max_length=2000)
	w: int | None = None
	h: int | None = None


class RunStyleIn(CamelModel):
	"""How a run of text is set beyond its marks: its colour, the colour behind it, and its size in
	points, 12 being a paragraph's normal text. One left out is the paragraph's own."""
	ink: Ink | None = None
	highlight: Highlight | None = None
	size: int | None = None


class ParagraphFormatIn(CamelModel):
	"""How one paragraph is set (domain.bookd.chapter_format). marks: [from, to, letters] in UTF-16
	units; letters from b (bold), i (italic), u (underline), s (strikethrough). styles: [from, to,
	style] the same way. kind "image": an illustration, `img` its picture and the paragraph's text its
	caption."""
	kind: Literal["heading", "subheading", "quote", "bullet", "number", "break", "image"] | None = None
	center: bool | None = None
	marks: list[tuple[int, int, str]] | None = Field(default=None, max_length=2000)
	styles: list[tuple[int, int, RunStyleIn]] | None = Field(default=None, max_length=2000)
	img: ImageRefIn | None = None


ChapterFormatIn = list[ParagraphFormatIn | None]


class ChapterIn(CamelModel):
	title: str = Field(default="", max_length=400)
	paragraphs: list[str] = Field(default=[], max_length=20_000)
	# with paragraphs: one entry per paragraph, null for plain ones; null for a plain chapter
	format: ChapterFormatIn | None = Field(default=None, max_length=20_000)


class ManuscriptIn(CamelModel):
	"""POST /studio/manuscripts: a new book, empty or with the chapters of a manuscript file."""
	title: str = Field(max_length=400)
	language: str | None = Field(default=None, max_length=12)
	chapters: list[ChapterIn] = Field(default=[], max_length=400)


class ManuscriptPatch(CamelModel):
	"""Only the fields given change."""
	title: str | None = Field(default=None, max_length=400)
	description: str | None = Field(default=None, max_length=8000)
	language: str | None = Field(default=None, max_length=12)
	genres: list[str] | None = Field(default=None, max_length=10)
	tags: list[str] | None = Field(default=None, max_length=30)
	year: int | None = None
	# null or kind "plain" for plain pages
	paper: PaperIn | None = None
	# all three together: a field left out goes back to bookd's own
	look: Look | None = None


class ImportIn(CamelModel):
	"""Chapters from a manuscript file, parsed on the device: after the others, or replacing them."""
	chapters: list[ChapterIn] = Field(max_length=400)
	replace: bool = False


class NewChapterIn(CamelModel):
	title: str | None = Field(default=None, max_length=400)
	# the chapter to put it after; the end without one
	after: str | None = None


class ChapterPatch(CamelModel):
	title: str | None = Field(default=None, max_length=400)
	paragraphs: list[str] | None = Field(default=None, max_length=20_000)
	# goes with paragraphs, replacing the chapter's formatting; null or left out for plain text
	format: ChapterFormatIn | None = Field(default=None, max_length=20_000)
	# the author's own date, YYYY-MM-DD, for their count of words written; UTC's when left out
	day: str | None = Field(default=None, max_length=10)


class ChapterPaperIn(CamelModel):
	"""The chapter's own paper: null to follow the book's, kind "plain" for plain pages."""
	paper: PaperIn | None = None


class ChapterLookIn(CamelModel):
	"""The chapter's own fonts and text colour, all three together: null, or a field left out, to follow
	the book's."""
	look: Look | None = None


class ChapterTargetIn(CamelModel):
	"""The words the author means the chapter to reach; null for none."""
	target: int | None = Field(default=None, ge=1, le=1_000_000)


class OrderIn(CamelModel):
	chapter_ids: list[str] = Field(max_length=400)


class CoverIn(CamelModel):
	"""A JPEG, PNG or WebP as base64 (a data: URL works too), up to 5 MB."""
	image: str = Field(max_length=7_200_000)


class ImageIn(CamelModel):
	"""A picture for the book (an illustration or a page background): JPEG, PNG or WebP as base64
	(a data: URL works too), up to 10 MB. Larger than 2400 px on a side, it's scaled down."""
	image: str = Field(max_length=14_000_000)


class UploadedImage(CamelModel):
	url: str
	width: int
	height: int


class SubmitIn(CamelModel):
	# they wrote it, or hold the rights to publish it
	rights_confirmed: bool


# --- admins ---


class ManuscriptAuthor(CamelModel):
	name: str
	username: str | None


class AdminManuscriptCard(ManuscriptCard):
	author: ManuscriptAuthor


class AdminManuscript(Manuscript):
	author: ManuscriptAuthor


class AdminManuscripts(CamelModel):
	total: int
	manuscripts: list[AdminManuscriptCard]
	next_offset: int | None


class ReviewNoteIn(CamelModel):
	note: str = Field(max_length=4000)
