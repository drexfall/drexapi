from typing import Literal

from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.plan import Term
from api.bookd.schemas.sharing import ChildControls, MemberBooks, Rank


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
	# what the member gets now: Casual once a paid plan lapses, the group's plan while a Duo or Family covers them
	tier: TierId
	# what they bought, lapsed or not
	own_tier: TierId | None = None
	# their own plan is a Duo or Family (they own it)
	family: bool = False
	# their own plan is a Duo
	duo: bool = False
	# the term of what they bought: monthly, annual or lifetime; null on Casual
	term: Term | None = None
	# when their own plan ends, or renews when auto_renew; null on Casual and Lifetime
	renews_at: str | None
	# a Razorpay Subscription charges again at renews_at (DELETE /me/subscription stops it)
	auto_renew: bool = False
	expired: bool = False
	# `tier` comes from a family they belong to
	via_family: bool = False
	# their drexapi username, unique and URL-safe: the app's /<username>/library
	username: str | None = None
	# the picture on their drexapi profile, if they set one
	avatar_url: str | None = None
	# their Auth0 token grants admin:bookd: the app shows them the bookd admin panel
	is_admin: bool = False
	# they confirmed they're 18 or over (needed to post, for a public profile and for author mode)
	adult_confirmed: bool = False
	profile_public: bool = False
	author: OwnAuthor | None = None
	# share "is reading" snippets with followers; null until the app has asked them
	share_reading: bool | None = None
	# their place in a family: they own one, belong to one, or neither
	family_role: Literal["owner", "member", "none"] = "none"
	# their rank in it: its owner is the admin; null outside one
	family_rank: Rank | None = None
	# how they get books they don't pay for: "add" unless their Duo's or Family's members ask first, or
	# can't
	book_rule: MemberBooks = "add"
	# a family child: the owner's switches below decide what they can do
	child: bool = False
	# the owner's switches; only for a child
	controls: ChildControls | None = None
