from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Callable, Protocol, TypeVar

import razorpay
from eventsourcing.application import AggregateNotFoundError, Application
from eventsourcing.persistence import IntegrityError
from eventsourcing.system import SingleThreadedRunner, System

from domain.bookd.aggregate import Reader, UnlockRefused
from domain.bookd.tiers import TIERS, unlock_period
from infrastructure.config import get_settings
from infrastructure.persistence.bookd import get_progress_store, get_reader_store
from infrastructure.projections.bookd import BookdReadModel

__all__ = [
    "Bookd",
    "PaymentRejected",
    "PaymentUnavailable",
    "UnlockRefused",
    "billing",
    "get_bookd_app",
]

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
        renews = None if TIERS[tier].price == 0 else (_now() + PERIOD).isoformat()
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

    def save_progress(
        self, sub: str, book: str, chapter_idx: int, paragraph: int
    ) -> None:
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


class PaymentRejected(Exception):
    """The payment proof didn't check out: a bad signature, or an order made for someone else."""


class PaymentUnavailable(Exception):
    """Razorpay couldn't be reached, or refused the request (e.g. bad keys)."""


# Razorpay refuses orders under ₹1.
MIN_AMOUNT = 100


class BillingProvider(Protocol):
    def change_tier(self, app: Bookd, sub: str, tier: str) -> tuple[dict, dict | None]:
        """Returns the member's read doc and what the app's checkout modal needs (None when
        no payment step: the plan changed at once)."""
        ...

    def confirm(
        self, app: Bookd, sub: str, order_id: str, payment_id: str, signature: str
    ) -> dict:
        """Checks what the checkout modal handed back and grants the plan the order was for.
        Returns the member's read doc. Raises PaymentRejected."""
        ...


class RazorPayBilling:
    """Razorpay Orders: change_tier makes an order, the app opens Razorpay Checkout's modal with
    its id, and confirm grants the plan once the payment signature checks out."""

    def _client(self) -> razorpay.Client:
        settings = get_settings()
        return razorpay.Client(auth=(settings.razorpay_id, settings.razorpay_secret))

    def change_tier(self, app, sub, tier):
        t = TIERS[tier]
        if t.price == 0:
            return app.apply_plan(sub, tier), None
        if t.price < MIN_AMOUNT:
            raise ValueError(f"{tier} costs less than Razorpay's minimum order.")
        try:
            order = self._client().order.create(
                {
                    "amount": t.price,
                    "currency": t.currency,
                    # Razorpay caps receipts at 40 characters, so the member goes in notes.
                    "receipt": f"bookd-{tier}-{int(_now().timestamp())}",
                    "notes": {"app": "bookd", "sub": sub, "tier": tier},
                }
            )
        except Exception as exc:  # the SDK raises requests and razorpay.errors exceptions
            raise PaymentUnavailable(str(exc)) from exc
        checkout = {
            "provider": "razorpay",
            "key_id": get_settings().razorpay_id,
            "order_id": order["id"],
            "amount": order["amount"],
            "currency": order["currency"],
            "tier": tier,
        }
        # Nothing changes until the payment is confirmed.
        return app.ensure(sub), checkout

    def confirm(self, app, sub, order_id, payment_id, signature):
        client = self._client()
        try:
            client.utility.verify_payment_signature(
                {
                    "razorpay_order_id": order_id,
                    "razorpay_payment_id": payment_id,
                    "razorpay_signature": signature,
                }
            )
        except razorpay.errors.SignatureVerificationError:
            raise PaymentRejected("We couldn't confirm that payment.")
        try:
            notes = client.order.fetch(order_id).get("notes") or {}
        except razorpay.errors.BadRequestError:
            raise PaymentRejected("We couldn't find that order.")
        except Exception as exc:
            raise PaymentUnavailable(str(exc)) from exc
        tier = notes.get("tier")
        if notes.get("sub") != sub or tier not in TIERS:
            raise PaymentRejected("That payment was for a different account.")
        return app.apply_plan(sub, tier)


billing: BillingProvider = RazorPayBilling()


@lru_cache
def get_runner() -> SingleThreadedRunner:
    system = System(pipes=[[Bookd, BookdReadModel]])
    runner = SingleThreadedRunner(system, env=get_settings().es_env())
    runner.start()
    return runner


def get_bookd_app() -> Bookd:
    return get_runner().get(Bookd)
