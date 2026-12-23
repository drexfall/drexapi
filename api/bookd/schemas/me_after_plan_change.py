from typing import Literal

from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.me import Me
from api.bookd.schemas.plan import Term


class Checkout(CamelModel):
	"""What the app's Razorpay Checkout modal opens with. The key secret never leaves drexapi.
	Monthly and yearly plans are subscriptions (subscription_id); Lifetime is an order (order_id)."""
	provider: Literal["razorpay"]
	kind: Literal["order", "subscription"] = "order"
	key_id: str
	order_id: str | None = None
	subscription_id: str | None = None
	# in the currency's minor unit (paise for INR): a subscription's charge each month or year
	amount: int
	currency: str
	tier: TierId
	term: Term = "monthly"
	# a subscription's first charge, when it waits for the plan the member has to end; null: now
	starts_at: str | None = None


class MeAfterPlanChange(Me):
	checkout: Checkout | None
