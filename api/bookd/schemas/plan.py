from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel


class Plan(CamelModel):
	id: TierId
	name: str
	price_cents: int
	tagline: str
	perks: list[str]
	monthly_books: int | None
	narration: bool
	read_aloud: bool
	screens: int
