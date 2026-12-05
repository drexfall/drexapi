from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Literal

TierId = Literal["peach", "navy", "gold"]
LockReason = Literal["sign_in", "upgrade", "unlock", "limit_reached"]

TIER_IDS: tuple[TierId, ...] = ("peach", "navy", "gold")
# Tier ids from before the Peach / Navy / Gold plans, as stored in old PlanChanged events and read models.
LEGACY_TIERS: dict[str, TierId] = {"free": "peach", "basic": "navy", "standard": "navy", "premium": "gold"}
# The plan every member starts on, and the one with nothing to pay.
FREE_TIER: TierId = "peach"
# The plan the app points people to.
SUGGESTED_TIER: TierId = "navy"

# Chapters of every book a visitor reads without an account: chapter 0 is the sample.
GUEST_CHAPTERS = 1
SAMPLE_CHAPTERS = GUEST_CHAPTERS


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
		perks=("Everything in Peach", "Every chapter of every licensed book"),
		chapters=None, user_books=True, narration=False, translations=False, read_aloud=True,
	),
	"gold": Tier(
		id="gold", name="Gold", price=29900, currency="INR", tagline="Listen, and read in your language",
		perks=("Everything in Navy", "Audiobooks narrated by people", "Translations"),
		chapters=None, user_books=True, narration=True, translations=True, read_aloud=True,
	),
}


def tier_id(stored: str | None) -> TierId:
	"""A stored tier id as one of today's: old ids map to the plan that replaced them."""
	if stored in TIERS:
		return stored  # type: ignore[return-value]
	return LEGACY_TIERS.get(stored or "", FREE_TIER)


def is_tier(value: object) -> bool:
	return isinstance(value, str) and value in TIERS


def monthly_unlocks(tier: str) -> int | None:
	"""Books a member may unlock in full per month: no plan sells unlocks now, so 0 on plans
	that stop at some chapters and None (no need) on plans that open every chapter."""
	return None if TIERS[tier_id(tier)].chapters is None else 0


def unlock_period(at: datetime | None = None) -> str:
	""""2026-12": the window a member's monthly unlocks count against (UTC)."""
	at = at or datetime.now(timezone.utc)
	return f"{at.year:04d}-{at.month:02d}"


@dataclass(frozen=True)
class Access:
	# None when signed out
	tier: TierId | None
	# this book is unlocked for the member this month (no plan sells unlocks now)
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
