from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.plan import Term


class OwnAuthor(CamelModel):
	"""The member's own author-mode settings (kept, hidden, while it's off)."""
	enabled: bool
	pen_name: str
	bio: str
	links: list[str]
	since: str | None


class User(CamelModel):
	id: str
	email: str | None
	name: str
	# what the member gets now: Peach once a timed plan lapses, Gold while a family covers them
	tier: TierId
	# what they bought, lapsed or not
	own_tier: TierId | None = None
	# the term of what they bought; null on Peach and on plans from before terms
	term: Term | None = None
	# when their own plan ends; null on Peach and Lifetime. Nothing renews by itself.
	renews_at: str | None
	expired: bool = False
	# `tier` comes from a family they belong to
	via_family: bool = False
	# their drexapi username, unique and URL-safe: the app's /<username>/library
	username: str | None = None
	# the picture on their drexapi profile, if they set one
	avatar_url: str | None = None
	# their Auth0 token grants admin:bookd: the app shows them the bookd admin panel
	is_admin: bool = False
	# they confirmed they're 18 or over (needed for a public profile and author mode)
	adult_confirmed: bool = False
	profile_public: bool = False
	author: OwnAuthor | None = None
