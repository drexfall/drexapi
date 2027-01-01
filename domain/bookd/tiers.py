from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Literal

TierId = Literal["casual", "enthusiast", "bookworm", "psychotic", "duo", "family"]
# Why a chapter doesn't open. Store builds of the app crash on a value they don't know, so these four
# stay: sign_in (a guest past the preview), unlock (a member can add the book now), limit_reached (no
# books left this month). upgrade is no longer sent; it stays for old builds.
LockReason = Literal["sign_in", "upgrade", "unlock", "limit_reached"]
# How long a purchase lasts: a month, a year, or for good.
Term = Literal["monthly", "annual", "lifetime"]

TIER_IDS: tuple[TierId, ...] = ("casual", "enthusiast", "bookworm", "psychotic", "duo", "family")
TERMS: tuple[Term, ...] = ("monthly", "annual", "lifetime")
# What's on sale now: every term, for every paid plan.
SOLD_TERMS: tuple[Term, ...] = TERMS
# A year costs 10 months' price, and Lifetime costs 60 months' price, paid once.
YEARLY_PAID_MONTHS = 10
LIFETIME_PAID_MONTHS = 60
TERM_MONTHS: dict[Term, int] = {"monthly": 1, "annual": YEARLY_PAID_MONTHS, "lifetime": LIFETIME_PAID_MONTHS}
# The plan every member starts on, and the one with nothing to pay.
FREE_TIER: TierId = "casual"
# The plan the app points people to.
SUGGESTED_TIER: TierId = "enthusiast"

# Chapters of any book anyone reads, signed in or not, without adding it to their library.
PREVIEW_CHAPTERS = 2
GUEST_CHAPTERS = PREVIEW_CHAPTERS

# Days a purchase adds. Lifetime has no end.
TERM_DAYS: dict[Term, int] = {"monthly": 30, "annual": 365}

# Terms sold as Razorpay Subscriptions: charged again each period until the member cancels. Lifetime
# is one payment.
RECURRING_TERMS: tuple[Term, ...] = ("monthly", "annual")
# Razorpay's plan period for each recurring term.
RAZORPAY_PERIODS: dict[Term, str] = {"monthly": "monthly", "annual": "yearly"}
# Billing cycles a subscription runs before it completes (Razorpay needs a number): 10 years of
# either. A member who wants more subscribes again.
SUBSCRIPTION_CYCLES: dict[Term, int] = {"monthly": 120, "annual": 10}
# Days an auto-renewing plan keeps running past renews_at while Razorpay retries a failed charge.
RENEWAL_GRACE_DAYS = 3

# Lending has ended; claimed lends keep working until they expire, and these say how long they ran.
LEND_DAYS = 14
LEND_CLAIM_DAYS = 7
# A member may join a family at most once in this many days (so a plan isn't a rotating group buy).
FAMILY_REJOIN_DAYS = 365


@dataclass(frozen=True)
class Tier:
	id: TierId
	name: str
	# paise a month
	price: int
	currency: str
	# books a month; on a Duo or Family, for everyone in it together. None = unlimited
	adds: int | None
	# people the plan covers, the owner included: 1, or 2 for a Duo and 5 for a Family
	seats: int
	# members can share books from their library with the rest of the group
	sharing: bool
	# the owner can make members who haven't confirmed 18+ child accounts
	child_controls: bool
	# everyone in it must have confirmed they're 18 or over. No plan sets it now (a Duo is for any two
	# people); the API still sends it for older builds
	adults_only: bool
	# where plans rank: a family member gets the better of their own plan and the family's, and a
	# Lifetime plan can only move up
	rank: int
	tagline: str
	perks: tuple[str, ...]

	@property
	def group(self) -> bool:
		"""A plan for more than one person: a Duo or a Family, with an invite code and members."""
		return self.seats > 1

	def price_for(self, term: str = "monthly") -> int:
		"""Paise for one term: a month, a year at 10 months' price, or Lifetime at 60 months' price."""
		return self.price * TERM_MONTHS.get(term, 1)  # type: ignore[call-overload]

	def doc(self, narration: bool = True) -> dict:
		"""`narration` False while the admins have recorded audiobooks switched off: no perk names them."""
		d = asdict(self)
		d["perks"] = [_WITHOUT_NARRATION if p == _EVERY_FEATURE and not narration else p for p in self.perks]
		d["narration"] = narration
		d["group"] = self.group
		d["annual_price"] = self.price_for("annual")
		d["lifetime_price"] = self.price_for("lifetime")
		return d


_EVERY_FEATURE = "Narration, read-aloud, translations and downloads"
_WITHOUT_NARRATION = "Read-aloud, translations and downloads"
_PREVIEW = "The first 2 chapters of every book"


def _solo(id: TierId, name: str, price: int, adds: int, rank: int) -> Tier:
	books = f"{adds} books a month"
	return Tier(
		id=id, name=name, price=price, currency="INR", adds=adds, seats=1, sharing=False, child_controls=False,
		adults_only=False, rank=rank, tagline=books, perks=(books, _PREVIEW, _EVERY_FEATURE),
	)


TIERS: dict[TierId, Tier] = {
	"casual": _solo("casual", "Casual", 0, 2, 0),
	"enthusiast": _solo("enthusiast", "Enthusiast", 9900, 5, 1),
	"bookworm": _solo("bookworm", "Bookworm", 19900, 15, 2),
	"psychotic": _solo("psychotic", "Psychotic", 24900, 25, 3),
	"duo": Tier(
		id="duo", name="Duo", price=34900, currency="INR", adds=35, seats=2, sharing=True, child_controls=False,
		adults_only=False, rank=4, tagline="35 books a month for 2 people",
		perks=("35 books a month between you", "For 2 people", "Share books with each other", _PREVIEW, _EVERY_FEATURE),
	),
	"family": Tier(
		id="family", name="Family", price=49900, currency="INR", adds=50, seats=5, sharing=True, child_controls=True,
		adults_only=False, rank=5, tagline="50 books a month for up to 5 people",
		perks=(
			"50 books a month between you", "Up to 5 people", "Share books with each other",
			"Child accounts, with books you approve", _PREVIEW, _EVERY_FEATURE,
		),
	),
}

# People a Family and a Duo cover, the owner included.
FAMILY_SEATS = TIERS["family"].seats
DUO_SEATS = TIERS["duo"].seats


# --- plans stored before these plans ---

# Ids written before plans v2, by PlanChanged / PlanBought events and by read docs without plan_v.
# They map by price: Peach was free, Navy ₹99, Gold ₹249 and Family Gold the family plan.
LEGACY_V1: dict[str, TierId] = {
	"free": "casual", "peach": "casual",
	"basic": "enthusiast", "standard": "enthusiast", "navy": "enthusiast",
	"premium": "psychotic", "gold": "psychotic",
	"family": "family",
}

# Ids a draft of plans v2 wrote (docs with plan_v 2, PlanSet events) before these names. That draft
# never shipped, so only development data holds them; they map by price like LEGACY_V1. A draft free
# family had no price, so it reads as Casual.
_V2_DRAFT: dict[str, TierId] = {"free": "casual", "silver": "enthusiast", "gold": "bookworm", "platinum": "psychotic"}


def legacy_plan(stored: str | None) -> TierId:
	"""Today's tier for an id stored before plans v2. Unknown ids read as Casual."""
	return LEGACY_V1.get(stored or "", FREE_TIER)


def v2_plan(stored: str | None, family: bool = False, duo: bool = False) -> TierId:
	"""Today's tier for an id written with plan_v 2: as written, or a draft id through _V2_DRAFT."""
	if stored in TIERS:
		return stored  # type: ignore[return-value]
	draft = _V2_DRAFT.get(stored or "", FREE_TIER)
	if family and draft != FREE_TIER:
		return "duo" if duo else "family"
	return draft


def plan_of(doc: dict | None) -> tuple[TierId, bool]:
	"""(tier, group) from a reader read doc: v2 docs as written, older docs through LEGACY_V1. group
	says the plan is a Duo or a Family, which the member owns."""
	if not doc:
		return FREE_TIER, False
	if doc.get("plan_v") == 2:
		tier = v2_plan(doc.get("tier"), bool(doc.get("family")), bool(doc.get("duo")))
	else:
		tier = legacy_plan(doc.get("tier"))
	return tier, TIERS[tier].group


def stored_ids(tier: str) -> tuple[list[str], list[str]]:
	"""The ids a read doc may hold for `tier`: written with plan_v 2, and from before it. For queries;
	plan_of reads one doc."""
	return (
		[tier, *(k for k, v in _V2_DRAFT.items() if v == tier)],
		[k for k, v in LEGACY_V1.items() if v == tier],
	)


def duo_of(doc: dict | None) -> bool:
	"""Whether a reader read doc's plan is a Duo."""
	return plan_of(doc)[0] == "duo"


def seats_of(doc: dict | None) -> int:
	"""People an owner's Duo or Family holds, the owner included. Outside one, a Family's size."""
	tier = TIERS[plan_of(doc)[0]]
	return tier.seats if tier.group else FAMILY_SEATS


def is_tier(value: object) -> bool:
	return isinstance(value, str) and value in TIERS


def is_term(value: object) -> bool:
	return isinstance(value, str) and value in TERMS


def sells(tier: str, term: str = "monthly") -> bool:
	"""Whether `tier` is paid for, for `term`. Casual costs nothing and applies at once."""
	return is_tier(tier) and term in SOLD_TERMS and TIERS[tier].price > 0  # type: ignore[index]


def monthly_adds(tier: str) -> int | None:
	"""Books a month on `tier`; None = unlimited."""
	return TIERS[tier].adds if is_tier(tier) else TIERS[FREE_TIER].adds  # type: ignore[index]


# --- the monthly add period ---


def add_period(at: datetime | None = None) -> str:
	""""2026-12": the month a member's adds count against (UTC)."""
	at = at or datetime.now(timezone.utc)
	return f"{at.year:04d}-{at.month:02d}"


# The old name: social code imports it.
unlock_period = add_period


def period_resets_on(period: str) -> str:
	""""2026-12" -> "2027-01-01": the day the next period's adds start."""
	year, month = (int(x) for x in period.split("-"))
	year, month = (year + 1, 1) if month == 12 else (year, month + 1)
	return f"{year:04d}-{month:02d}-01"
