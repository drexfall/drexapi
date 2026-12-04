from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel


class User(CamelModel):
	id: str
	email: str | None
	name: str
	tier: TierId
	renews_at: str | None
