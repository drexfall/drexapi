from typing import Literal

from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel

Term = Literal["monthly", "annual", "lifetime"]


class Plan(CamelModel):
	id: TierId
	name: str
	# monthly, in the currency's minor unit (paise for INR)
	price: int
	currency: str
	tagline: str
	perks: list[str]
	# chapters of each licensed book; None = all
	chapters: int | None
	user_books: bool
	narration: bool
	translations: bool
	read_aloud: bool
	# a year paid at once, in paise; None when there's no annual price
	annual_price: int | None = None
	# books a member may lend a friend each month
	lends: int = 0
	# people the plan covers, the payer included
	seats: int = 1


class PlanOffer(CamelModel):
	"""Something on sale: a plan for a term at today's price."""
	tier: TierId
	term: Term
	# in paise
	price: int
	# how long it lasts; None for Lifetime
	days: int | None
	# Lifetime at the founder price (the first buyers only)
	founder: bool = False


class Plans(CamelModel):
	plans: list[Plan]
	# every (plan, term) on sale with its price; Lifetime is Gold for good
	offers: list[PlanOffer] = []
	# chapters of every book a visitor reads without an account
	guest_chapters: int
	# the plan the app points people to
	suggested: TierId
	# books a Lifetime member may open in full each calendar year (fair use)
	lifetime_yearly_books: int
	# days a claimed lend opens its book for, and days a lend link stays claimable
	lend_days: int
	lend_claim_days: int
