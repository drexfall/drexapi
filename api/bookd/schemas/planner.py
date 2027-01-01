"""The studio's writing tools (/bookd/studio/manuscripts/{id}/plan and its neighbours). The author's
own: no route of the admins' returns any of these."""

from typing import Any, Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel

Stage = Literal["todo", "draft", "revise", "done"]
NoteKind = Literal["character", "place", "note"]


class BookGoal(CamelModel):
	words: int | None
	# YYYY-MM-DD
	due: str | None


class ChapterPlan(CamelModel):
	id: str
	synopsis: str
	# null: nobody set one, so the app goes by whether the chapter has words in it
	stage: Stage | None
	notes: str


class StoryNote(CamelModel):
	id: str
	kind: NoteKind
	name: str
	# one line: who a character is to the story, where a place is
	about: str
	text: str
	created_at: str
	updated_at: str


class DeletedChapter(CamelModel):
	"""A chapter the author deleted in the last 30 days, which can still come back."""
	id: str
	title: str
	words: int
	at: str


class BookPlan(CamelModel):
	goal: BookGoal
	chapters: list[ChapterPlan]
	notes: list[StoryNote]
	deleted: list[DeletedChapter]


class ChapterVersion(CamelModel):
	id: str
	# when the chapter was last saved with this text
	at: str
	words: int
	title: str
	# the author's name for it; null for one bookd kept by itself
	label: str | None
	named: bool


class ChapterVersions(CamelModel):
	versions: list[ChapterVersion]


class VersionText(ChapterVersion):
	paragraphs: list[str]
	format: list[dict[str, Any] | None] | None = None


class ChapterText(CamelModel):
	id: str
	title: str
	paragraphs: list[str]
	format: list[dict[str, Any] | None] | None = None


class BookText(CamelModel):
	chapters: list[ChapterText]


class WritingDay(CamelModel):
	day: str
	# words typed and cut
	added: int
	removed: int
	# how long the book (or all of them) was at the end of the day
	words: int


class BestDay(CamelModel):
	day: str
	words: int


class WritingProgress(CamelModel):
	"""GET /studio/progress?days=&book=&today=."""
	# words the author means to write a day; null for no goal
	daily: int | None
	today: str
	written_today: int
	days: list[WritingDay]
	# days in a row with words written, up to today or yesterday
	streak: int
	longest_streak: int
	# over the period
	written: int
	days_written: int
	best: BestDay | None
	# the first day bookd counted; null when it hasn't counted any
	since: str | None


# --- input ---


class BookGoalIn(CamelModel):
	words: int | None = Field(default=None, ge=1, le=1_000_000)
	due: str | None = Field(default=None, max_length=10)


class DailyGoalIn(CamelModel):
	words: int | None = Field(default=None, ge=1, le=50_000)


class ChapterPlanIn(CamelModel):
	"""Only the fields given change."""
	synopsis: str | None = Field(default=None, max_length=4000)
	stage: Stage | None = None
	notes: str | None = Field(default=None, max_length=40_000)


class StoryNoteIn(CamelModel):
	kind: NoteKind
	name: str = Field(default="", max_length=240)
	about: str = Field(default="", max_length=600)
	text: str = Field(default="", max_length=40_000)


class VersionIn(CamelModel):
	label: str = Field(max_length=240)
