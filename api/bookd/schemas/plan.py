from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel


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


class Plans(CamelModel):
	plans: list[Plan]
	# chapters of every book a visitor reads without an account
	guest_chapters: int
	# the plan the app points people to
	suggested: TierId
