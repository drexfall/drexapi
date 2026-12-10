from pydantic import Field

from api.bookd.schemas.base import CamelModel


class TagRatingIn(CamelModel):
	tag: str = Field(max_length=40)
	rating: int = Field(ge=0, le=100)


class ReviewIn(CamelModel):
	"""PUT /me/reviews/:slug. A rating (0-100 %), some text, or both. With tag ratings the
	overall rating is their average, whatever `rating` says."""
	rating: int | None = Field(default=None, ge=0, le=100)
	tags: list[TagRatingIn] = Field(default=[], max_length=12)
	text: str = Field(default="", max_length=12_000)
	spoiler: bool = False
