from pydantic import BaseModel


class ProfilePatch(BaseModel):
	display_name: str | None = None
	bio: str | None = None
	avatar_url: str | None = None
	links: dict | None = None
	is_public: bool | None = None
