"""bookd plans and the rules that decide what each one can open.

The bookd app keeps a copy of this table (packages/shared/src/tiers.ts) to show
prices, perks and lock icons. This module is the one the API enforces; change
both together, or have the app read GET /bookd/plans instead.
"""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Literal

TierId = Literal["free", "basic", "standard", "premium"]
LockReason = Literal["sign_in", "upgrade", "unlock", "limit_reached"]

TIER_IDS: tuple[TierId, ...] = ("free", "basic", "standard", "premium")

# Chapter 0 is the free sample.
SAMPLE_CHAPTERS = 1


@dataclass(frozen=True)
class Tier:
	id: TierId
	name: str
	# monthly price in US cents
	price_cents: int
	tagline: str
	perks: tuple[str, ...]
	# books a member may unlock per calendar month; None = unlimited
	monthly_books: int | None
	# human-narrated audiobooks
	narration: bool
	# the device voice reads any chapter the member can open
	read_aloud: bool
	# screens that can read at the same time (advertised, not enforced yet)
	screens: int

	def doc(self) -> dict:
		d = asdict(self)
		d["perks"] = list(self.perks)
		return d


TIERS: dict[TierId, Tier] = {
	"free": Tier(
		id="free", name="Free", price_cents=0, tagline="Try any book",
		perks=("First chapter of every book", "My List and saved reading position"),
		monthly_books=0, narration=False, read_aloud=True, screens=1,
	),
	"basic": Tier(
		id="basic", name="Basic", price_cents=499, tagline="A couple of books a month",
		perks=("2 full books a month, and you choose which", "First chapter of everything else"),
		monthly_books=2, narration=False, read_aloud=True, screens=1,
	),
	"standard": Tier(
		id="standard", name="Standard", price_cents=999, tagline="Read whatever you want",
		perks=("Every chapter of every book", "2 screens at once"),
		monthly_books=None, narration=False, read_aloud=True, screens=2,
	),
	"premium": Tier(
		id="premium", name="Premium", price_cents=1499, tagline="Read it or listen to it",
		perks=(
			"Everything in Standard", "Audiobooks narrated by people",
			"Keeps playing when your phone locks", "4 screens at once",
		),
		monthly_books=None, narration=True, read_aloud=True, screens=4,
	),
}


def is_tier(value: object) -> bool:
	return isinstance(value, str) and value in TIERS


def unlock_period(at: datetime | None = None) -> str:
	""""2026-12": the window a Basic member's monthly unlocks count against (UTC)."""
	at = at or datetime.now(timezone.utc)
	return f"{at.year:04d}-{at.month:02d}"


@dataclass(frozen=True)
class Access:
	# None when signed out
	tier: TierId | None
	# this book is unlocked for the member this month (Basic)
	unlocked: bool = False
	# unlocks already used this month (Basic)
	unlocks_used: int = 0


def chapter_lock(access: Access, chapter_idx: int) -> LockReason | None:
	"""None when the chapter opens, else why it doesn't."""
	if chapter_idx < SAMPLE_CHAPTERS:
		return None
	if access.tier is None:
		return "sign_in"
	monthly = TIERS[access.tier].monthly_books
	if monthly is None or access.unlocked:
		return None
	if monthly == 0:
		return "upgrade"
	return "unlock" if access.unlocks_used < monthly else "limit_reached"


def narration_lock(tier: TierId | None) -> LockReason | None:
	if tier is None:
		return "sign_in"
	return None if TIERS[tier].narration else "upgrade"
