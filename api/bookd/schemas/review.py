from typing import Literal

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.reviewer import Reviewer


class TagRating(CamelModel):
	tag: str
	# 0-100 (%)
	rating: int


class Review(CamelModel):
	id: str
	# 0-100 (%); null when they only wrote text. With tag ratings, their average.
	rating: int | None
	# how they rated the book on each of its tags; empty when they didn't
	tags: list[TagRating] = []
	# plain text with line breaks; empty for a rating alone
	text: str
	# the app hides the text until the reader asks to see it
	spoiler: bool
	# goodreads: brought over by a Goodreads import
	source: Literal["bookd", "goodreads"]
	created_at: str
	updated_at: str
	reviewer: Reviewer
	# written by whoever is asking
	mine: bool
