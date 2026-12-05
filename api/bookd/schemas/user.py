from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel


class User(CamelModel):
	id: str
	email: str | None
	name: str
	tier: TierId
	renews_at: str | None
	# their drexapi username, unique and URL-safe: the app's /<username>/library
	username: str | None = None
	# the picture on their drexapi profile, if they set one
	avatar_url: str | None = None
