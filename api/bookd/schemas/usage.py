from api.bookd.schemas.base import CamelModel


class Usage(CamelModel):
	# the month adds count against, "2026-12" (UTC)
	period: str
	# books added to the library this month
	adds_used: int
	# books a month the member's plan allows (a Duo's or Family's, for everyone in it); null = unlimited
	adds_allowed: int | None
	# the member is in a Duo or Family whose books everyone in it shares
	pooled: bool = False
	# books everyone in that Duo or Family added this month, the member included; adds_used outside one
	pool_used: int = 0
	# the day the next month's books start, "2027-01-01"
	resets_on: str
	# For app builds from before plans v2: poolUsed, and addsAllowed with 9999 for unlimited.
	unlocks_used: int
	unlocks_allowed: int | None
	# Lending has ended: always 0.
	lends_used: int = 0
	lends_allowed: int = 0
