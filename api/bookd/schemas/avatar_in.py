from pydantic import Field

from api.bookd.schemas.base import CamelModel


class AvatarIn(CamelModel):
	"""PUT /me/avatar: JPEG, PNG or WebP as base64 (a data: URL works too), up to 5 MB. It's cut to a
	centred square and scaled to 512 px."""
	image: str = Field(max_length=7_000_000)
