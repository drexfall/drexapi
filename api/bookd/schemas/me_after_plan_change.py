from typing import Literal

from domain.bookd.tiers import TierId

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.me import Me
from api.bookd.schemas.plan import Term


class Checkout(CamelModel):
	"""What the app's Razorpay Checkout modal opens with. The key secret never leaves drexapi."""
	provider: Literal["razorpay"]
	key_id: str
	order_id: str
	# in the currency's minor unit (paise for INR)
	amount: int
	currency: str
	tier: TierId
	term: Term = "monthly"


class MeAfterPlanChange(Me):
	checkout: Checkout | None
