from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, Field, StringConstraints


def _web_url(value: str) -> str:
	"""Public profiles render these as links and images: http(s) only, no javascript: or data:."""
	value = value.strip()
	parts = urlsplit(value)
	if parts.scheme not in ("http", "https") or not parts.hostname:
		raise ValueError("must be an http(s) URL with a host")
	return value


def _avatar(value: str) -> str:
	return "" if not value.strip() else _web_url(value)


WebUrl = Annotated[str, StringConstraints(max_length=2048), AfterValidator(_web_url)]
LinkLabel = Annotated[str, StringConstraints(min_length=1, max_length=64)]


class ProfilePatch(BaseModel):
	display_name: str | None = Field(default=None, max_length=128)
	bio: str | None = Field(default=None, max_length=2000)
	# "" clears the avatar
	avatar_url: Annotated[str, StringConstraints(max_length=2048), AfterValidator(_avatar)] | None = None
	links: dict[LinkLabel, WebUrl] | None = Field(default=None, max_length=20)
	is_public: bool | None = None
