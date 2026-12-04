from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel


class SubscriptionIn(CamelModel):
	tier: TierId
