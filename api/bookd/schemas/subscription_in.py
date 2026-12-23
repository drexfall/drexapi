from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel


class SubscriptionIn(CamelModel):
	"""POST /me/subscription. A paid plan for a month, a year or for life; Casual applies at once."""
	# 3: the app opens subscriptions for monthly and yearly plans. 2: plans v2, paid once, so only
	# Casual and Lifetime are sold to it. A web tab on an older bundle gets 409 reload.
	v: Literal[2, 3] | None = None
	# casual, enthusiast, bookworm, psychotic, duo or family. Checked by the route after v, since an
	# old bundle sends old ids.
	tier: str = Field(max_length=20)
	# monthly; annual, a year for 10 months' price; or lifetime, for good at 60 months' price. Ignored
	# for Casual.
	term: Literal["monthly", "annual", "lifetime"] = "monthly"
