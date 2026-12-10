from uuid import NAMESPACE_URL, UUID, uuid5

from eventsourcing.domain import Aggregate, event

from domain.bookd.tiers import FREE_TIER, TIERS, is_term, is_tier, monthly_unlocks, sells, tier_id


class UnlockRefused(Exception):
	"""The member's plan has no unlocks left this month (or none at all)."""

	def __init__(self, reason: str, allowed: int | None):
		super().__init__(reason)
		self.reason = reason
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
		self._reset()

	def _reset(self) -> None:
		self.tier = FREE_TIER
		# ISO timestamp the paid period ends; None on a free plan
		self.renews_at: str | None = None
		# {"2026-12": ["dracula", ...]}
		self.unlocks: dict[str, list[str]] = {}
		# [{"book": slug, "added_at": iso}] newest first
		self.my_list: list[dict] = []
		# "monthly" / "annual" / "lifetime" for a bought plan; None on Peach and on plans from
		# before terms (they were monthly)
		self.term: str | None = None
		# ISO time the member confirmed they are 18 or over; only that is kept, not their birth date
		self.adult_confirmed_at: str | None = None
		# their reader profile (Library, reviews, year in review) can be seen by anyone
		self.profile_public = False
		# author mode: {"enabled", "pen_name", "bio", "links", "since"}; None if never turned on.
		# Turned off it stays, hidden, so turning it back on brings back snippets and followers.
		self.author: dict | None = None

	# --- plan ---

	def change_plan(self, tier: str, renews_at: str | None) -> None:
		if not is_tier(tier):
			raise ValueError(f"unknown tier: {tier}")
		self._plan_changed(tier=tier, renews_at=None if TIERS[tier].price == 0 else renews_at)

	@event("PlanChanged")
	def _plan_changed(self, tier: str, renews_at: str | None) -> None:
		# Old events carry the ids of the plans before Peach / Navy / Gold.
		self.tier = tier_id(tier)
		self.renews_at = renews_at
		self.term = None

	def buy_plan(self, tier: str, term: str, renews_at: str | None) -> None:
		"""A paid plan for `term`: renews_at is when it ends, None for Lifetime."""
		if not (is_tier(tier) and is_term(term) and sells(tier, term)):
			raise ValueError(f"{tier} isn't sold {term}")
		self._plan_bought(tier=tier, term=term, renews_at=None if term == "lifetime" else renews_at)

	@event("PlanBought")
	def _plan_bought(self, tier: str, term: str, renews_at: str | None) -> None:
		self.tier = tier_id(tier)
		self.term = term
		self.renews_at = renews_at

	# --- monthly unlocks (no plan sells them now; kept for old events) ---

	def unlocks_used(self, period: str) -> int:
		return len(self.unlocks.get(period, []))

	def has_unlocked(self, book: str, period: str) -> bool:
		return book in self.unlocks.get(period, [])

	def unlock(self, book: str, period: str) -> int:
		"""Spend one of this month's unlocks on `book`. Returns unlocks used.

		Unlocking a book twice in a month is free and records nothing."""
		allowed = monthly_unlocks(self.tier)
		if allowed == 0:
			raise UnlockRefused("upgrade", allowed)
		if allowed is None or self.has_unlocked(book, period):
			return self.unlocks_used(period)
		if self.unlocks_used(period) >= allowed:
			raise UnlockRefused("limit_reached", allowed)
		self._book_unlocked(book=book, period=period)
		return self.unlocks_used(period)

	@event("BookUnlocked")
	def _book_unlocked(self, book: str, period: str) -> None:
		self.unlocks = {**self.unlocks, period: [*self.unlocks.get(period, []), book]}

	# --- Lifetime's yearly cap (books opened past the free chapters, per calendar year) ---

	def count_book(self, book: str, year: str, cap: int) -> int:
		"""Count `book` against the year's cap. Returns books counted this year; a book already
		counted this year is free. Raises UnlockRefused("limit_reached") at the cap.
		Stored as unlocks under the year ("2026"), apart from the monthly periods ("2026-12")."""
		if self.has_unlocked(book, year):
			return self.unlocks_used(year)
		if self.unlocks_used(year) >= cap:
			raise UnlockRefused("limit_reached", cap)
		self._book_unlocked(book=book, period=year)
		return self.unlocks_used(year)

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

	# --- Library (the saved list) ---

	def in_list(self, book: str) -> bool:
		return any(i["book"] == book for i in self.my_list)

	def add_to_list(self, book: str, at: str) -> None:
		if not self.in_list(book):
			self._listed(book=book, at=at)

	def remove_from_list(self, book: str) -> None:
		if self.in_list(book):
			self._unlisted(book=book)

	@event("Listed")
	def _listed(self, book: str, at: str) -> None:
		self.my_list = [{"book": book, "added_at": at}, *self.my_list]

	@event("Unlisted")
	def _unlisted(self, book: str) -> None:
		self.my_list = [i for i in self.my_list if i["book"] != book]

	# --- erasure ---

	@event("Erased")
	def erase(self) -> None:
		"""The member deleted their bookd data (or their whole account): back to a
		fresh member on the free plan. The sub stays, so signing in again reuses this stream."""
		self._reset()
