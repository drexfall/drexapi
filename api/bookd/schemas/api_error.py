from api.bookd.schemas.base import CamelModel


class ApiError(CamelModel):
	# locked for reading locks, forbidden for social and family refusals, refused or plan_refused for
	# plan and family changes
	error: str
	message: str
	# Why, for the app to branch on: a LockReason (sign_in, unlock, limit_reached) on locked, else a
	# code such as under_18, child, paid_plan, family_has_members, order_expired or reload.
	reason: str | None = None
