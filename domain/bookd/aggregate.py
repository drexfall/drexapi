"""Write model: one Reader per Auth0 `sub`, holding everything bookd decides on.

Plan, monthly unlocks and My List live together because the unlock rule needs
the plan: one aggregate means one version number, so two taps racing for the
last unlock conflict on save instead of both succeeding.

Not here on purpose:
- reading progress: saved every few paragraphs, nothing reads its history, so it
  is a plain read-model record (see domain/bookd/readmodels/store.py);
- the catalog: imported text, rarely changes, far too large for events.
"""
from uuid import NAMESPACE_URL, UUID, uuid5

from eventsourcing.domain import Aggregate, event

from domain.bookd.tiers import TIERS, is_tier


class UnlockRefused(Exception):
	"""The member's plan has no unlocks left this month (or none at all)."""

	def __init__(self, reason: str, allowed: int | None):
		super().__init__(reason)
		self.reason = reason
		self.allowed = allowed


class Reader(Aggregate):
	@staticmethod
	def create_id(sub: str) -> UUID:
		return uuid5(NAMESPACE_URL, f"/bookd/readers/{sub}")

	@event("Joined")
	def __init__(self, sub: str):
		self.sub = sub
		self._reset()

	def _reset(self) -> None:
		self.tier = "free"
		# ISO timestamp the paid period ends; None on Free
		self.renews_at: str | None = None
		# {"2026-12": ["dracula", ...]}
		self.unlocks: dict[str, list[str]] = {}
		# [{"book": slug, "added_at": iso}] newest first
		self.my_list: list[dict] = []

	# --- plan ---

	def change_plan(self, tier: str, renews_at: str | None) -> None:
		if not is_tier(tier):
			raise ValueError(f"unknown tier: {tier}")
		self._plan_changed(tier=tier, renews_at=None if tier == "free" else renews_at)

	@event("PlanChanged")
	def _plan_changed(self, tier: str, renews_at: str | None) -> None:
		self.tier = tier
		self.renews_at = renews_at

	# --- monthly unlocks (Basic) ---

	def unlocks_used(self, period: str) -> int:
		return len(self.unlocks.get(period, []))

	def has_unlocked(self, book: str, period: str) -> bool:
		return book in self.unlocks.get(period, [])

	def unlock(self, book: str, period: str) -> int:
		"""Spend one of this month's unlocks on `book`. Returns unlocks used.

		Unlocking a book twice in a month is free and records nothing."""
		allowed = TIERS[self.tier].monthly_books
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

	# --- My List ---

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
		fresh Free member. The sub stays, so signing in again reuses this stream."""
		self._reset()
