"""bookd application (command side) + system wiring.

Every command loads the member's Reader, creating it on first use, and saves it.
Two requests changing the same Reader at once (two taps on Unlock) make the
second save fail with a version conflict; `_retry` reloads and runs it again,
so the aggregate's rules see the first change.
"""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Callable, Protocol, TypeVar

from eventsourcing.application import AggregateNotFoundError, Application
from eventsourcing.persistence import IntegrityError
from eventsourcing.system import SingleThreadedRunner, System

from domain.bookd.aggregate import Reader, UnlockRefused
from domain.bookd.tiers import unlock_period
from infrastructure.config import get_settings
from infrastructure.persistence.bookd import get_progress_store, get_reader_store
from infrastructure.projections.bookd import BookdReadModel

__all__ = ["Bookd", "UnlockRefused", "billing", "get_bookd_app"]

T = TypeVar("T")

# A paid period, until real billing sets renewals from the provider.
PERIOD = timedelta(days=30)


def _now() -> datetime:
	return datetime.now(timezone.utc)


class Bookd(Application):
	def _load(self, sub: str) -> Reader:
		try:
			return self.repository.get(Reader.create_id(sub))
		except AggregateNotFoundError:
			return Reader(sub=sub)

	def _retry(self, sub: str, fn: Callable[[Reader], T], attempts: int = 3) -> T:
		for i in range(attempts):
			reader = self._load(sub)
			result = fn(reader)
			try:
				self.save(reader)
				return result
			except IntegrityError:
				if i == attempts - 1:
					raise
		raise AssertionError("unreachable")

	def ensure(self, sub: str) -> dict:
		"""The member's read doc, making the Reader on first sight."""
		doc = get_reader_store().get_by_sub(sub)
		if doc:
			return doc
		self._retry(sub, lambda r: None)
		return get_reader_store().get_by_sub(sub)

	def apply_plan(self, sub: str, tier: str) -> dict:
		renews = None if tier == "free" else (_now() + PERIOD).isoformat()
		self._retry(sub, lambda r: r.change_plan(tier, renews))
		return get_reader_store().get_by_sub(sub)

	def unlock(self, sub: str, book: str) -> int:
		"""Unlocks used this month after unlocking `book`. Raises UnlockRefused."""
		period = unlock_period()
		return self._retry(sub, lambda r: r.unlock(book, period))

	def add_to_list(self, sub: str, book: str) -> None:
		self._retry(sub, lambda r: r.add_to_list(book, _now().isoformat()))

	def remove_from_list(self, sub: str, book: str) -> None:
		self._retry(sub, lambda r: r.remove_from_list(book))

	def save_progress(self, sub: str, book: str, chapter_idx: int, paragraph: int) -> None:
		# Not an event: see domain/bookd/aggregate.py.
		get_progress_store().put(sub, book, chapter_idx, paragraph)

	def erase(self, sub: str) -> None:
		"""Forget the member's bookd data: plan, unlocks, list, progress."""
		get_progress_store().delete_all(sub)
		if get_reader_store().get_by_sub(sub) is None:
			try:
				self.repository.get(Reader.create_id(sub))
			except AggregateNotFoundError:
				return
		self._retry(sub, lambda r: r.erase())


class BillingProvider(Protocol):
	def change_tier(self, app: Bookd, sub: str, tier: str) -> tuple[dict, str | None]:
		"""Returns the member's read doc and a checkout URL (None when no payment step)."""
		...


class FakeBilling:
	"""Grants the plan at once. A Stripe provider would return a Checkout URL
	instead and apply the plan from its webhook once payment clears."""

	def change_tier(self, app: Bookd, sub: str, tier: str) -> tuple[dict, str | None]:
		return app.apply_plan(sub, tier), None


billing: BillingProvider = FakeBilling()


@lru_cache
def get_runner() -> SingleThreadedRunner:
	system = System(pipes=[[Bookd, BookdReadModel]])
	runner = SingleThreadedRunner(system, env=get_settings().es_env())
	runner.start()
	return runner


def get_bookd_app() -> Bookd:
	return get_runner().get(Bookd)
