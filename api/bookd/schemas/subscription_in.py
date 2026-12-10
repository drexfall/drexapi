from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.plan import Term


class SubscriptionIn(CamelModel):
	tier: TierId
	# ignored for Peach; lifetime only with gold
	term: Term = "monthly"
