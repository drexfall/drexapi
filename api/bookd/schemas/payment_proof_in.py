from api.bookd.schemas.base import CamelModel


class PaymentProofIn(CamelModel):
	"""What Razorpay Checkout's handler returns, for drexapi to check the signature."""
	razorpay_order_id: str
	razorpay_payment_id: str
	razorpay_signature: str
