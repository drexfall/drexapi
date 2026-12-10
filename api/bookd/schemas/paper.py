from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel

PaperKind = Literal["plain", "ivory", "linen", "cold-press", "crumpled", "fibre", "dotted", "blue", "aged", "image"]


class Paper(CamelModel):
	"""A book's page background (domain.bookd.paper). Absent or null: plain pages, white or dark brown."""
	kind: PaperKind
	# kind "image": the author's picture, and one for dark mode (null: the apps darken `image`)
	image: str | None = None
	image_dark: str | None = None
	# kind "image": how much of the page colour lies over the picture, 0 to 0.9
	fade: float | None = None


class PaperIn(CamelModel):
	"""kind "plain" (or a null paper) for plain pages. For "image", `image` and `imageDark` must be
	pictures uploaded to the book (POST /studio/manuscripts/:id/images)."""
	kind: PaperKind
	image: str | None = Field(default=None, max_length=2000)
	image_dark: str | None = Field(default=None, max_length=2000)
	fade: float | None = Field(default=None, ge=0, le=0.9)
