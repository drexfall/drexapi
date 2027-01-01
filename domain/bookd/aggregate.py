from uuid import NAMESPACE_URL, UUID, uuid5

from eventsourcing.domain import Aggregate, event

from domain.bookd.tiers import FREE_TIER, TIERS, is_term, is_tier, legacy_plan, v2_plan


class QuotaReached(Exception):
	"""No books left to add this month. `allowed` is the month's allowance."""

	def __init__(self, allowed: int | None):
		super().__init__("limit_reached")
		self.allowed = allowed


class AdultRequired(Exception):
	"""Public profiles and author mode are for members who confirmed they are 18 or over."""


class Reader(Aggregate):
	@staticmethod
	def create_id(sub: str) -> UUID:
		return uuid5(NAMESPACE_URL, f"/bookd/readers/{sub}")

	@event("Joined")
	def __init__(self, sub: str):
		self.sub = sub
		# Books added each month: {"2026-12": ["dracula", ...]}. Outside _reset, so erasing an
		# account can't hand back a month's books.
		self.adds: dict[str, list[str]] = {}
		self._reset()

	def _reset(self) -> None:
		self.tier = FREE_TIER
		# the plan is a Duo or a Family, which the member owns (follows from tier)
		self.family = False
		# the plan is a Duo (follows from tier)
		self.duo = False
		# ISO timestamp the paid period ends; None on Casual and on Lifetime
		self.renews_at: str | None = None
		# Old monthly unlocks and Lifetime's yearly count: {"2026-12": [...], "2026": [...]}. Nothing
		# writes these now; they stay so old events replay, and never count against adds.
		self.unlocks: dict[str, list[str]] = {}
		# [{"book": slug, "added_at": iso}] newest first
		self.my_list: list[dict] = []
		# Slugs of books someone paid for in the Marketplace, for this member to keep. They never count
		# against a month's books, and one taken out of the library goes back in for nothing.
		self.bought: list[str] = []
		# "monthly", "annual" or "lifetime" for a bought plan; None on Casual and on plans from before
		# terms (they were monthly)
		self.term: str | None = None
		# ISO time the member confirmed they are 18 or over; only that is kept, not their birth date
		self.adult_confirmed_at: str | None = None
		# their reader profile (Library, reviews, year in review) can be seen by anyone
		self.profile_public = False
		# author mode: {"enabled", "pen_name", "bio", "links", "since"}; None if never turned on.
		# Turned off it stays, hidden, so turning it back on brings back snippets and followers.
		self.author: dict | None = None
		# ISO time the member deactivated their account; None while active. Deactivated, their
		# profile, reviews, snippets, comments and published books are hidden until they sign in again.
		self.deactivated_at: str | None = None
		# share "is reading" snippets with followers; None until the member is asked
		self.share_reading: bool | None = None
		# The Razorpay Subscription that renews the plan: its id, and created_at (unix seconds, so a
		# late webhook for an older one can't take over). None when the plan was bought outright.
		self.subscription_id: str | None = None
		self.subscription_created_at: int | None = None
		# Razorpay will charge again at renews_at. False once cancelled, halted or completed: the plan
		# then runs until renews_at and lapses.
		self.auto_renew = False

	# --- plan ---

	def _take_plan(self, tier: str) -> None:
		self.tier = tier
		self.family = TIERS[tier].group  # type: ignore[index]
		self.duo = tier == "duo"

	@event("PlanChanged")
	def _plan_changed(self, tier: str, renews_at: str | None) -> None:
		# Only events stored before plans v2: their ids map through LEGACY_V1.
		self._take_plan(legacy_plan(tier))
		self.renews_at = renews_at
		self.term = None

	@event("PlanBought")
	def _plan_bought(self, tier: str, term: str, renews_at: str | None) -> None:
		# Only events stored before plans v2, as above.
		self._take_plan(legacy_plan(tier))
		self.term = term
		self.renews_at = renews_at

	def set_plan(self, tier: str, renews_at: str | None, term: str | None = "monthly") -> None:
		"""The member's plan from now on. renews_at is when it ends: None for Casual and Lifetime.
		Whether it's a Duo or a Family follows from the tier. Setting the plan they already have
		records nothing."""
		if not is_tier(tier):
			raise ValueError(f"unknown tier: {tier}")
		if term is not None and not is_term(term):
			raise ValueError(f"unknown term: {term}")
		if (self.tier, self.renews_at, self.term) == (tier, renews_at, term):
			return
		group = TIERS[tier].group  # type: ignore[index]
		self._plan_set(tier=tier, family=group, renews_at=renews_at, term=term, duo=tier == "duo")

	@event("PlanSet")
	def _plan_set(
		self, tier: str, family: bool, renews_at: str | None, term: str | None = "monthly", duo: bool = False
	) -> None:
		# family and duo are stored for readers of the event log; the tier decides both. Events a draft
		# of plans v2 wrote carry its ids, which v2_plan maps.
		self._take_plan(v2_plan(tier, family, duo))
		self.renews_at = renews_at
		self.term = term

	def set_subscription(self, subscription_id: str | None, created_at: int | None, auto_renew: bool) -> None:
		"""The Razorpay Subscription behind the plan, and whether it will charge again. Setting what's
		there already records nothing."""
		if (self.subscription_id, self.subscription_created_at, self.auto_renew) == (
			subscription_id, created_at, auto_renew,
		):
			return
		self._subscription_set(subscription_id=subscription_id, created_at=created_at, auto_renew=auto_renew)

	@event("SubscriptionSet")
	def _subscription_set(self, subscription_id: str | None, created_at: int | None, auto_renew: bool) -> None:
		self.subscription_id = subscription_id
		self.subscription_created_at = created_at
		self.auto_renew = auto_renew

	# --- old monthly unlocks (nothing writes them now; kept so old events replay) ---

	@event("BookUnlocked")
	def _book_unlocked(self, book: str, period: str) -> None:
		self.unlocks = {**self.unlocks, period: [*self.unlocks.get(period, []), book]}

	# --- age, public profile, author mode ---

	def confirm_adult(self, at: str) -> None:
		if self.adult_confirmed_at is None:
			self._adult_confirmed(at=at)

	@event("AdultConfirmed")
	def _adult_confirmed(self, at: str) -> None:
		self.adult_confirmed_at = at

	def set_profile_public(self, public: bool) -> None:
		if public and self.adult_confirmed_at is None:
			raise AdultRequired()
		if public != self.profile_public:
			self._profile_visibility_changed(public=public)

	@event("ProfileVisibilityChanged")
	def _profile_visibility_changed(self, public: bool) -> None:
		self.profile_public = public

	def enable_author(self, pen_name: str, bio: str, links: list[str], at: str) -> None:
		if self.adult_confirmed_at is None:
			raise AdultRequired()
		self._author_enabled(pen_name=pen_name, bio=bio, links=list(links), at=at)

	@event("AuthorModeEnabled")
	def _author_enabled(self, pen_name: str, bio: str, links: list[str], at: str) -> None:
		since = (self.author or {}).get("since") or at
		self.author = {"enabled": True, "pen_name": pen_name, "bio": bio, "links": list(links), "since": since}

	def update_author(self, pen_name: str, bio: str, links: list[str]) -> None:
		if not (self.author and self.author.get("enabled")):
			raise ValueError("author mode is off")
		self._author_updated(pen_name=pen_name, bio=bio, links=list(links))

	@event("AuthorProfileUpdated")
	def _author_updated(self, pen_name: str, bio: str, links: list[str]) -> None:
		self.author = {**(self.author or {}), "pen_name": pen_name, "bio": bio, "links": list(links)}

	def disable_author(self) -> None:
		if self.author and self.author.get("enabled"):
			self._author_disabled()

	@event("AuthorModeDisabled")
	def _author_disabled(self) -> None:
		self.author = {**(self.author or {}), "enabled": False}

	# --- reading status ---

	def set_share_reading(self, on: bool) -> None:
		# The first answer is recorded even when it's "off": None means never asked.
		if self.share_reading is None or self.share_reading != bool(on):
			self._reading_share_changed(on=bool(on))

	@event("ReadingShareChanged")
	def _reading_share_changed(self, on: bool) -> None:
		self.share_reading = on

	# --- Library (the saved list) and the monthly adds ---

	def in_list(self, book: str) -> bool:
		return any(i["book"] == book for i in self.my_list)

	def adds_used(self, period: str) -> int:
		return len(self.adds.get(period, []))

	def add_book(self, book: str, period: str, at: str, allowed: int | None) -> int:
		"""Adds `book` to the library. Returns adds used this period.
		In the library already: nothing happens. Added earlier this period, or bought: listed again for
		free (Listed). Otherwise spends an add (BookAdded); raises QuotaReached when none are left."""
		if self.in_list(book):
			return self.adds_used(period)
		if book in self.adds.get(period, []) or book in self.bought:
			self._listed(book=book, at=at)
			return self.adds_used(period)
		if allowed is not None and self.adds_used(period) >= allowed:
			raise QuotaReached(allowed)
		self._book_added(book=book, period=period, at=at)
		return self.adds_used(period)

	@event("BookAdded")
	def _book_added(self, book: str, period: str, at: str) -> None:
		self.my_list = [{"book": book, "added_at": at}, *self.my_list]
		self.adds = {**self.adds, period: [*self.adds.get(period, []), book]}

	def buy_book(self, book: str, at: str, order: str) -> None:
		"""A book paid for by `order`: theirs to keep, and in the library now. Bought already: nothing
		happens, so granting an order twice is safe."""
		if book not in self.bought:
			self._book_bought(book=book, at=at, order=order)

	@event("BookBought")
	def _book_bought(self, book: str, at: str, order: str) -> None:
		self.bought = [*self.bought, book]
		if not self.in_list(book):
			self.my_list = [{"book": book, "added_at": at}, *self.my_list]

	def remove_from_list(self, book: str) -> None:
		# Removing gives no add back: the month's ledger keeps the book.
		if self.in_list(book):
			self._unlisted(book=book)

	@event("Listed")
	def _listed(self, book: str, at: str) -> None:
		self.my_list = [{"book": book, "added_at": at}, *self.my_list]

	@event("Unlisted")
	def _unlisted(self, book: str) -> None:
		self.my_list = [i for i in self.my_list if i["book"] != book]

	# --- deactivation ---

	def deactivate(self, at: str) -> None:
		if self.deactivated_at is None:
			self._deactivated(at=at)

	@event("Deactivated")
	def _deactivated(self, at: str) -> None:
		self.deactivated_at = at

	def reactivate(self) -> None:
		if self.deactivated_at is not None:
			self._reactivated()

	@event("Reactivated")
	def _reactivated(self) -> None:
		self.deactivated_at = None

	# --- erasure ---

	@event("Erased")
	def erase(self) -> None:
		"""The member deleted their bookd data (or their whole account): back to a fresh member on
		Casual. The sub stays, so signing in again reuses this stream. The month's adds stay
		spent."""
		self._reset()
