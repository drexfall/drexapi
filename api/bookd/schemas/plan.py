from typing import Literal

from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel

Term = Literal["monthly", "annual", "lifetime"]


class Plan(CamelModel):
	id: TierId
	name: str
	# a month, in the currency's minor unit (paise for INR)
	price: int
	# a year paid at once (10 months' price), and Lifetime paid once (60 months' price); 0 on Casual
	annual_price: int
	lifetime_price: int
	currency: str
	# books a month; on a Duo or Family, for everyone in it together. null = unlimited
	adds: int | None
	# people the plan covers, the owner included
	seats: int
	# a Duo or a Family: an invite code and members
	group: bool
	# members share books from their libraries with each other
	sharing: bool
	# the owner can make members who haven't confirmed 18+ child accounts
	child_controls: bool
	# everyone in it confirmed they're 18 or over
	adults_only: bool
	# casual 0, enthusiast 1, bookworm 2, psychotic 3, duo 4, family 5
	rank: int
	tagline: str
	perks: list[str]
	# For app builds from before plans v2, which read these: every feature is on every plan now.
	chapters: int | None = None
	narration: bool = True
	user_books: bool = True
	translations: bool = True
	read_aloud: bool = True


class PlanOffer(CamelModel):
	"""Something on sale: a plan for a month, a year or for life."""
	tier: TierId
	term: Term = "monthly"
	# in paise, for the whole term
	price: int
	# how long it lasts: 30 or 365; null for Lifetime and Casual, which don't end
	days: int | None = 30


class Plans(CamelModel):
	plans: list[Plan]
	# every plan and term on sale with its price; Casual costs nothing
	offers: list[PlanOffer] = []
	# chapters of any book everyone reads without adding it to their library
	preview_chapters: int
	# chapters of every book a visitor reads without an account
	guest_chapters: int
	# the plan the app points people to
	suggested: TierId
	# a year costs this many months' price, and Lifetime this many, paid once
	yearly_paid_months: int = 10
	lifetime_paid_months: int = 60
	# people a Family and a Duo cover, the owner included
	family_seats: int
	duo_seats: int = 2
