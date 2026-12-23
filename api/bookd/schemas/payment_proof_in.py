from pydantic import Field, model_validator

from api.bookd.schemas.base import CamelModel


class PaymentProofIn(CamelModel):
	"""What Razorpay Checkout's handler returns, for drexapi to check the signature: an order id
	(Lifetime) or a subscription id (monthly and yearly plans)."""
	razorpay_order_id: str | None = Field(default=None, max_length=40)
	razorpay_subscription_id: str | None = Field(default=None, max_length=40)
	razorpay_payment_id: str = Field(max_length=40)
	razorpay_signature: str = Field(max_length=128)

	@model_validator(mode="after")
	def _one_id(self) -> "PaymentProofIn":
		if bool(self.razorpay_order_id) == bool(self.razorpay_subscription_id):
			raise ValueError("Send razorpayOrderId or razorpaySubscriptionId.")
		return self
