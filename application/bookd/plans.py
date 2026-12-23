"""What a member's plan gives them right now.

A member's stored plan is what they last set or bought: a tier, which may be a Duo or a Family. What
they get is the better of:
- their own plan, while it lasts: a paid plan ends at `renews_at`, which each charge of its Razorpay
  Subscription moves on (service.apply_subscription); Casual and Lifetime never end. A lapsed plan
  falls back to Casual. A lapsed Duo or Family keeps its members and child accounts, but gives them
  nothing until the owner buys it again;
- the owner's plan, while they belong to a Duo or Family whose owner's plan still runs.

Plans differ in books a month. A Duo's or Family's books are for everyone in it together: each book
anyone in it adds uses one of the group's books for the month. Every check of how many books a member
may add goes through `effective`; callers in one request work it out once and pass it down.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from domain.bookd.tiers import (
	FREE_TIER,
	RENEWAL_GRACE_DAYS,
	SOLD_TERMS,
	TERM_DAYS,
	TIERS,
	TierId,
	add_period,
	plan_of,
	sells,
)
from infrastructure.persistence.bookd import get_reader_store
from infrastructure.persistence.bookd_social import get_family_store


def _now_iso() -> str:
	return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Effective:
	# what the member gets now
	tier: TierId
	# what they bought, lapsed or not
	own_tier: TierId
	# their own plan is a Duo or Family (they own it)
	family: bool
	# their own paid plan ran out
	expired: bool
	# tier comes from a Duo or Family they belong to
	via_family: bool
	# the owner of the Duo or Family they belong to, if any (whether or not that plan runs now)
	family_owner: str | None
	# books a month at `tier`: on a Duo or Family, for everyone in it together. None = unlimited
	adds: int | None
	# the member draws on a Duo's or Family's books, shared with everyone in it
	pooled: bool = False
	# books the others in that Duo or Family added this month; 0 outside one
	others_used: int = 0

	@property
	def allowance(self) -> int | None:
		"""How many books the member's own count for the month may reach: the plan's books less what
		the rest of their group used. May be below what they used already, when the group spent it."""
		return None if self.adds is None else self.adds - self.others_used

	def left(self, used: int) -> int | None:
		"""Books still to add this month, given the member added `used`; None = unlimited."""
		allowance = self.allowance
		return None if allowance is None else max(0, allowance - used)


def own_active(reader: dict, now: str | None = None) -> bool:
	"""Whether the member's own plan still runs. A plan a Razorpay Subscription renews keeps running
	RENEWAL_GRACE_DAYS past renews_at, while the charge goes through or is retried."""
	tier, _ = plan_of(reader)
	if tier == FREE_TIER or reader.get("term") == "lifetime":
		return True
	renews = reader.get("renews_at")
	# A paid plan with no end is Lifetime from before terms were stored.
	if renews is None:
		return True
	if reader.get("auto_renew"):
		renews = (datetime.fromisoformat(renews) + timedelta(days=RENEWAL_GRACE_DAYS)).isoformat()
	return renews > (now or _now_iso())


def group_active(owner: dict | None, now: str | None = None) -> bool:
	"""Whether `owner`'s Duo or Family gives its members anything now: a group plan that still runs."""
	return bool(owner) and plan_of(owner)[1] and own_active(owner, now)  # type: ignore[arg-type]


def _own_now(reader: dict, now: str) -> TierId:
	"""The member's own tier if it still runs, else Casual."""
	return plan_of(reader)[0] if own_active(reader, now) else FREE_TIER


def _others_used(owner: str, sub: str) -> int:
	"""Books everyone in `owner`'s group but `sub` added this month."""
	period = add_period()
	others = [owner, *(m["sub"] for m in get_family_store().members(owner))]
	readers = get_reader_store().get_many_by_sub([s for s in others if s != sub])
	return sum(len((r.get("adds") or {}).get(period, [])) for r in readers.values())


def effective(reader: dict | None, now: str | None = None) -> Effective | None:
	"""None for a visitor without an account."""
	if reader is None:
		return None
	now = now or _now_iso()
	sub = reader["sub"]
	own, family = plan_of(reader)
	active = own_active(reader, now)
	best: TierId = own if active else FREE_TIER
	# whose group's books the member draws on, if anyone's
	pool: str | None = sub if family and active else None

	membership = get_family_store().membership(sub)
	owner = membership.get("family") if membership else None
	if owner == sub:
		owner = None
	via_family = False
	if owner:
		payer = get_reader_store().get_by_sub(owner)
		# A group stands while the owner's stored plan is a Duo or Family, lapsed or not; it gives
		# its plan only while that plan runs.
		if payer and plan_of(payer)[1]:
			theirs = _own_now(payer, now)
			if TIERS[theirs].rank > TIERS[best].rank:
				best, via_family = theirs, True
				pool = owner if TIERS[theirs].group else None

	return Effective(
		tier=best,
		own_tier=own,
		family=family,
		expired=not active,
		via_family=via_family,
		family_owner=owner,
		adds=TIERS[best].adds,
		pooled=pool is not None,
		others_used=_others_used(pool, sub) if pool else 0,
	)


def tier_of(reader: dict | None) -> TierId | None:
	e = effective(reader)
	return e.tier if e else None


def price_of(tier: str, term: str = "monthly") -> int:
	"""What one term of `tier` costs, in paise. Raises ValueError for an unknown tier or a term that
	isn't sold."""
	if tier not in TIERS:
		raise ValueError(f"There's no plan called {tier}.")
	if term not in SOLD_TERMS:
		raise ValueError(f"Plans are sold monthly, yearly or for life, not {term}.")
	return TIERS[tier].price_for(term)  # type: ignore[index]


def offers() -> list[dict]:
	"""Everything on sale: each paid plan for a month, a year (10 months' price) or for life (60
	months' price, paid once), and Casual, which costs nothing. days is None for Lifetime."""
	out = []
	for t in TIERS.values():
		if t.price == 0:
			out.append({"tier": t.id, "term": "monthly", "price": 0, "days": None})
			continue
		for term in SOLD_TERMS:
			if sells(t.id, term):
				out.append({"tier": t.id, "term": term, "price": t.price_for(term), "days": TERM_DAYS.get(term)})
	return out
