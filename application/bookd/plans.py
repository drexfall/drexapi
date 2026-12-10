"""What a member's plan gives them right now.

A member's stored plan is what they last bought (or Peach). What they get is the better of:
- their own plan, while it lasts: a timed plan ends at `renews_at` (nothing renews by itself),
  Lifetime and Peach never end;
- Gold, while they belong to a family whose payer's Family Gold plan lasts.

Every check of what a member may read, hear or lend goes through `effective`.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from domain.bookd.tiers import (
	FREE_TIER,
	LIFETIME_FOUNDER_PRICE,
	LIFETIME_FOUNDER_SEATS,
	LIFETIME_PRICE,
	LIFETIME_TIER,
	LIFETIME_YEARLY_BOOKS,
	TIERS,
	TierId,
	sells,
	tier_id,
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
	# the term of what they bought (None on Peach and on plans from before terms)
	term: str | None
	# their own plan has run out (then `tier` is Peach unless a family covers them)
	expired: bool
	# `tier` comes from a family they belong to, not from their own plan
	via_family: bool
	# the payer of the family they belong to, if any (whether or not its plan lasts)
	family_owner: str | None
	# a Lifetime member's yearly book cap applies; None otherwise
	yearly_cap: int | None


def own_active(reader: dict, now: str | None = None) -> bool:
	"""Whether the member's own plan still runs."""
	tier = tier_id(reader.get("tier"))
	if TIERS[tier].price == 0:
		return True
	renews = reader.get("renews_at")
	return renews is None or renews > (now or _now_iso())


def effective(reader: dict | None, now: str | None = None) -> Effective | None:
	"""None for a visitor without an account."""
	if reader is None:
		return None
	now = now or _now_iso()
	own = tier_id(reader.get("tier"))
	active = own_active(reader, now)
	best: TierId = own if active else FREE_TIER

	membership = get_family_store().membership(reader["sub"])
	owner = membership.get("family") if membership else None
	via_family = False
	if owner and owner != reader["sub"]:
		payer = get_reader_store().get_by_sub(owner)
		if payer and tier_id(payer.get("tier")) == "family" and own_active(payer, now):
			if TIERS["gold"].rank > TIERS[best].rank:
				best, via_family = "gold", True

	lifetime = active and reader.get("term") == "lifetime" and not via_family
	return Effective(
		tier=best,
		own_tier=own,
		term=reader.get("term"),
		expired=not active,
		via_family=via_family,
		family_owner=owner,
		yearly_cap=LIFETIME_YEARLY_BOOKS if lifetime else None,
	)


def tier_of(reader: dict | None) -> TierId | None:
	e = effective(reader)
	return e.tier if e else None


def lifetime_price() -> tuple[int, bool]:
	"""(price in paise, whether it is the founder price): founder until LIFETIME_FOUNDER_SEATS are sold."""
	sold = get_reader_store().count_term("lifetime")
	founder = sold < LIFETIME_FOUNDER_SEATS
	return (LIFETIME_FOUNDER_PRICE if founder else LIFETIME_PRICE), founder


def price_of(tier: str, term: str) -> int:
	"""What (tier, term) costs now, in paise. Raises ValueError if it isn't sold."""
	if not sells(tier, term):
		raise ValueError(f"{tier} isn't sold {term}.")
	t = TIERS[tier]  # type: ignore[index]
	if term == "lifetime":
		return lifetime_price()[0]
	if term == "annual":
		return t.annual_price  # type: ignore[return-value]
	return t.price


def offers() -> list[dict]:
	"""Every (tier, term) on sale with its price, for the plan picker."""
	out = []
	for t in TIERS.values():
		if t.price == 0:
			continue
		out.append({"tier": t.id, "term": "monthly", "price": t.price, "days": 30, "founder": False})
		if t.annual_price is not None:
			out.append({"tier": t.id, "term": "annual", "price": t.annual_price, "days": 365, "founder": False})
	price, founder = lifetime_price()
	out.append({"tier": LIFETIME_TIER, "term": "lifetime", "price": price, "days": None, "founder": founder})
	return out
