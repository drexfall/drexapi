from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Literal

TierId = Literal["peach", "navy", "gold", "family"]
LockReason = Literal["sign_in", "upgrade", "unlock", "limit_reached"]
# How long a purchase lasts: a month, a year, or for good (Lifetime, Gold only).
Term = Literal["monthly", "annual", "lifetime"]

TIER_IDS: tuple[TierId, ...] = ("peach", "navy", "gold", "family")
TERMS: tuple[Term, ...] = ("monthly", "annual", "lifetime")
# Tier ids from before the Peach / Navy / Gold plans, as stored in old PlanChanged events and read models.
LEGACY_TIERS: dict[str, TierId] = {"free": "peach", "basic": "navy", "standard": "navy", "premium": "gold"}
# The plan every member starts on, and the one with nothing to pay.
FREE_TIER: TierId = "peach"
# The plan the app points people to.
SUGGESTED_TIER: TierId = "navy"

# Chapters of every book a visitor reads without an account: chapter 0 is the sample.
GUEST_CHAPTERS = 1
SAMPLE_CHAPTERS = GUEST_CHAPTERS

# Days a timed purchase adds. Lifetime has no end.
TERM_DAYS: dict[Term, int] = {"monthly": 30, "annual": 365}

# Lifetime is Gold for good. The first LIFETIME_FOUNDER_SEATS sold go at the founder price.
LIFETIME_TIER: TierId = "gold"
LIFETIME_PRICE = 799900
LIFETIME_FOUNDER_PRICE = 499900
LIFETIME_FOUNDER_SEATS = 200
# A fair-use cap: books a Lifetime member may open past the free chapters in a calendar year.
LIFETIME_YEARLY_BOOKS = 1000

# A lend opens one book in full for this long once claimed; unclaimed, the link lapses after CLAIM_DAYS.
LEND_DAYS = 14
LEND_CLAIM_DAYS = 7
# A member may join a family at most once in this many days (so a plan isn't a rotating group buy).
FAMILY_REJOIN_DAYS = 365


@dataclass(frozen=True)
class Tier:
	id: TierId
	name: str
	# monthly price in the currency's minor unit (paise for INR)
	price: int
	currency: str
	tagline: str
	perks: tuple[str, ...]
	# chapters of each licensed book the member can read; None = all of them
	chapters: int | None
	# every book submitted by readers, in full
	user_books: bool
	# human-narrated audiobooks
	narration: bool
	# books in other languages
	translations: bool
	# the device voice reads any chapter the member can open
	read_aloud: bool
	# a year paid at once, in paise; None when the plan has no annual price
	annual_price: int | None = None
	# books a member may lend a friend each month
	lends: int = 0
	# people the plan covers, the payer included
	seats: int = 1
	# where plans rank against each other: a member gets the best of what they bought and their family's
	rank: int = 0

	def doc(self) -> dict:
		d = asdict(self)
		d["perks"] = list(self.perks)
		return d


TIERS: dict[TierId, Tier] = {
	"peach": Tier(
		id="peach", name="Peach", price=0, currency="INR", tagline="Start reading",
		perks=("Every book submitted by readers", "First 2 chapters of every licensed book", "Library and saved reading position"),
		chapters=2, user_books=True, narration=False, translations=False, read_aloud=True,
	),
	"navy": Tier(
		id="navy", name="Navy", price=9900, currency="INR", tagline="Read every book",
		perks=("Everything in Peach", "Every chapter of every licensed book", "Lend 1 book a month"),
		chapters=None, user_books=True, narration=False, translations=False, read_aloud=True,
		annual_price=99900, lends=1, rank=1,
	),
	"gold": Tier(
		id="gold", name="Gold", price=24900, currency="INR", tagline="Listen, and read in your language",
		perks=("Everything in Navy", "Audiobooks narrated by people", "Translations", "Lend 3 books a month"),
		chapters=None, user_books=True, narration=True, translations=True, read_aloud=True,
		annual_price=249900, lends=3, rank=2,
	),
	"family": Tier(
		id="family", name="Family Gold", price=44900, currency="INR", tagline="Gold for up to 5 people",
		perks=("Everything in Gold, for up to 5 people", "Everyone keeps their own library and progress", "Lend 3 books a month each"),
		chapters=None, user_books=True, narration=True, translations=True, read_aloud=True,
		annual_price=449900, lends=3, seats=5, rank=2,
	),
}


def tier_id(stored: str | None) -> TierId:
	"""A stored tier id as one of today's: old ids map to the plan that replaced them."""
	if stored in TIERS:
		return stored  # type: ignore[return-value]
	return LEGACY_TIERS.get(stored or "", FREE_TIER)


def is_tier(value: object) -> bool:
	return isinstance(value, str) and value in TIERS


def is_term(value: object) -> bool:
	return isinstance(value, str) and value in TERMS


def sells(tier: str, term: str) -> bool:
	"""Whether (tier, term) is something a member can buy."""
	if not is_tier(tier) or TIERS[tier].price == 0:
		return False
	if term == "lifetime":
		return tier == LIFETIME_TIER
	if term == "annual":
		return TIERS[tier].annual_price is not None
	return term == "monthly"


def monthly_unlocks(tier: str) -> int | None:
	"""Books a member may unlock in full per month: no plan sells unlocks now, so 0 on plans
	that stop at some chapters and None (no need) on plans that open every chapter."""
	return None if TIERS[tier_id(tier)].chapters is None else 0


def unlock_period(at: datetime | None = None) -> str:
	""""2026-12": the window a member's monthly unlocks and lends count against (UTC)."""
	at = at or datetime.now(timezone.utc)
	return f"{at.year:04d}-{at.month:02d}"


def cap_period(at: datetime | None = None) -> str:
	""""2026": the window a Lifetime member's yearly book cap counts against (UTC). Stored beside
	the monthly unlock periods, which always have a month in them."""
	at = at or datetime.now(timezone.utc)
	return f"{at.year:04d}"


@dataclass(frozen=True)
class Access:
	# None when signed out
	tier: TierId | None
	# this book is open in full for the member: unlocked this month, or lent to them
	unlocked: bool = False
	# unlocks already used this month
	unlocks_used: int = 0


def chapter_lock(access: Access, chapter_idx: int) -> LockReason | None:
	"""None when the chapter opens, else why it doesn't."""
	if access.tier is None:
		return None if chapter_idx < GUEST_CHAPTERS else "sign_in"
	chapters = TIERS[tier_id(access.tier)].chapters
	if chapters is None or chapter_idx < chapters or access.unlocked:
		return None
	return "upgrade"


def narration_lock(tier: TierId | None) -> LockReason | None:
	if tier is None:
		return "sign_in"
	return None if TIERS[tier_id(tier)].narration else "upgrade"
