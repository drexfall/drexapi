from api.bookd.schemas.me import Me


class MeAfterPlanChange(Me):
	checkout_url: str | None
