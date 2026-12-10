from api.bookd.schemas.base import CamelModel


class Reviewer(CamelModel):
	"""Who wrote a review, as shown beside it: their display name (or username) and picture."""
	name: str
	username: str | None = None
	avatar_url: str | None = None
