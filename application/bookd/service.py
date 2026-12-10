from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Callable, Protocol, TypeVar

import razorpay
from eventsourcing.application import AggregateNotFoundError, Application
from eventsourcing.persistence import IntegrityError
from eventsourcing.system import SingleThreadedRunner, System

from application.bookd import plans, reviews
from application.bookd.goodreads import READING_SHELF, Match
from domain.bookd.aggregate import AdultRequired, Reader, UnlockRefused
from domain.bookd.tiers import TERM_DAYS, TIERS, cap_period, sells, unlock_period
from infrastructure.config import get_settings
from infrastructure.persistence.bookd import (
    get_progress_store,
    get_reader_store,
    get_review_store,
)
from infrastructure.persistence.bookd_ops import get_event_store, reader_uid
from infrastructure.persistence.bookd_social import (
    get_block_store,
    get_comment_store,
    get_family_store,
    get_follow_store,
    get_lend_store,
    get_report_store,
    get_snippet_store,
)
from infrastructure.projections.bookd import BookdReadModel

__all__ = [
    "AdultRequired",
    "Bookd",
    "PaymentRejected",
    "PlanRefused",
    "PaymentUnavailable",
    "UnlockRefused",
    "billing",
    "get_bookd_app",
]

T = TypeVar("T")



class PlanRefused(Exception):
    """A plan change that would throw away something paid for, e.g. leaving Lifetime."""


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
        """Move to a free plan at once (paid plans go through buy_plan after payment)."""
        if TIERS[tier].price != 0:
            raise ValueError(f"{tier} is a paid plan: use buy_plan.")
        reader = self.ensure(sub)
        if reader.get("term") == "lifetime":
            raise PlanRefused("Lifetime is yours for good: there's nothing to cancel.")
        self._retry(sub, lambda r: r.change_plan(tier, None))
        return get_reader_store().get_by_sub(sub)

    def buy_plan(self, sub: str, tier: str, term: str) -> dict:
        """Grant a paid plan once its payment checks out. Buying the plan you're on adds the
        new period to what's left of it; any other plan starts now."""

        def grant(r: Reader) -> None:
            if term == "lifetime":
                r.buy_plan(tier, term, None)
                return
            now = _now()
            start = now
            if r.tier == tier and r.renews_at and r.term != "lifetime":
                current = datetime.fromisoformat(r.renews_at)
                if current > now:
                    start = current
            r.buy_plan(tier, term, (start + timedelta(days=TERM_DAYS[term])).isoformat())

        self._retry(sub, grant)
        return get_reader_store().get_by_sub(sub)

    def count_book(self, sub: str, book: str, cap: int) -> int:
        """Count `book` against a Lifetime member's yearly cap. Raises UnlockRefused."""
        year = cap_period()
        return self._retry(sub, lambda r: r.count_book(book, year, cap))

    # --- age, public profile, author mode ---

    def confirm_adult(self, sub: str) -> None:
        self._retry(sub, lambda r: r.confirm_adult(_now().isoformat()))

    def set_profile_public(self, sub: str, public: bool) -> dict:
        """Raises AdultRequired when making it public without confirming 18+."""
        self._retry(sub, lambda r: r.set_profile_public(public))
        return get_reader_store().get_by_sub(sub)

    def enable_author(self, sub: str, pen_name: str, bio: str, links: list[str]) -> dict:
        """Raises AdultRequired without a confirmed 18+."""
        self._retry(sub, lambda r: r.enable_author(pen_name, bio, links, _now().isoformat()))
        return get_reader_store().get_by_sub(sub)

    def update_author(self, sub: str, pen_name: str, bio: str, links: list[str]) -> dict:
        self._retry(sub, lambda r: r.update_author(pen_name, bio, links))
        return get_reader_store().get_by_sub(sub)

    def disable_author(self, sub: str) -> dict:
        self._retry(sub, lambda r: r.disable_author())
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

    # --- reviews (not events: see application/bookd/reviews.py) ---

    def save_review(
        self,
        sub: str,
        book: str,
        rating: int | None,
        text: str,
        spoiler: bool,
        reviewer: dict,
        tags: list[dict] | None = None,
        book_tags: list[str] | None = None,
    ) -> dict:
        """Write or rewrite the member's review of `book`. Raises reviews.ReviewInvalid."""
        store = get_review_store()
        doc = reviews.make_doc(
            sub=sub,
            book=book,
            rating=rating,
            text=text,
            spoiler=spoiler,
            reviewer=reviewer,
            tags=tags,
            book_tags=book_tags,
            existing=store.get(sub, book),
        )
        store.put(doc)
        # Their name or picture may have changed since their other reviews.
        store.set_reviewer(sub, reviewer)
        return doc

    def delete_review(self, sub: str, book: str) -> bool:
        return get_review_store().delete(sub, book)

    def import_goodreads(
        self,
        sub: str,
        reviewer: dict,
        matches: list[Match],
        shelves: set[str],
        overwrite: bool,
    ) -> dict:
        """Apply a Goodreads import (application/bookd/goodreads.py): reviews for rated or
        reviewed books, the Library for books on `shelves`, Reading now for currently-reading."""
        store = get_review_store()
        added = kept = 0
        for m in matches:
            if m.row.rating is None and not m.row.review:
                continue
            existing = store.get(sub, m.slug)
            if existing and not overwrite:
                kept += 1
                continue
            store.put(
                reviews.make_doc(
                    sub=sub,
                    book=m.slug,
                    # Goodreads' 1-5 stars as bookd's percent: 1 star is 20%, 5 stars 100%.
                    rating=None if m.row.rating is None else m.row.rating * 20,
                    text=m.row.review,
                    spoiler=m.row.spoiler,
                    reviewer=reviewer,
                    existing=existing,
                    source="goodreads",
                    at=m.row.date,
                )
            )
            added += 1
        if added:
            store.set_reviewer(sub, reviewer)

        # Oldest first, so the Library ends up newest first as Goodreads had it.
        shelved = sorted(
            (m for m in matches if m.shelves & shelves), key=lambda m: m.row.date or ""
        )

        def save_all(r: Reader) -> int:
            new = [m for m in shelved if not r.in_list(m.slug)]
            for m in new:
                r.add_to_list(m.slug, m.row.date or _now().isoformat())
            return len(new)

        listed = self._retry(sub, save_all) if shelved else 0

        reading = 0
        if READING_SHELF in shelves:
            progress = get_progress_store()
            for m in matches:
                if READING_SHELF in m.shelves and progress.get(sub, m.slug) is None:
                    progress.put(sub, m.slug, 0, 0)
                    reading += 1
        return {
            "reviews_added": added,
            "reviews_kept": kept,
            "library_added": listed,
            "reading_added": reading,
        }

    def erase(self, sub: str) -> None:
        """Forget the member's bookd data: plan, unlocks, list, progress, reviews, usage stats,
        snippets and the comments on them, their own comments, follows, blocks, lends and family.
        Reports they sent stay for the moderation record, without their name."""
        get_progress_store().delete_all(sub)
        get_review_store().delete_all(sub)
        get_event_store().delete_uid(reader_uid(sub))
        snippets, comments = get_snippet_store(), get_comment_store()
        get_comment_store().delete_for_snippets(snippets.ids_by_author(sub))
        snippets.delete_all(sub)
        for sid, n in comments.delete_by(sub).items():
            snippets.add_comments(sid, -n)
        get_follow_store().delete_all(sub)
        get_block_store().delete_all(sub)
        get_lend_store().delete_all(sub)
        get_report_store().forget_reporter(sub)
        families = get_family_store()
        families.delete_family(sub)
        families.delete_member(sub)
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
    def change_tier(self, app: Bookd, sub: str, tier: str, term: str = "monthly") -> tuple[dict, dict | None]:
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

    def change_tier(self, app, sub, tier, term="monthly"):
        t = TIERS[tier]
        if t.price == 0:
            return app.apply_plan(sub, tier), None
        amount = check_purchase(app, sub, tier, term)
        try:
            order = self._client().order.create(
                {
                    "amount": amount,
                    "currency": t.currency,
                    # Razorpay caps receipts at 40 characters, so the member goes in notes.
                    "receipt": f"bookd-{tier}-{term[0]}-{int(_now().timestamp())}",
                    "notes": {"app": "bookd", "sub": sub, "tier": tier, "term": term},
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
            "term": term,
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
        # Orders from before terms were all monthly.
        term = notes.get("term") or "monthly"
        if notes.get("sub") != sub or tier not in TIERS or not sells(tier, term):
            raise PaymentRejected("That payment was for a different account.")
        return app.buy_plan(sub, tier, term)


def check_purchase(app: Bookd, sub: str, tier: str, term: str) -> int:
    """The price of (tier, term) for this member, in paise. Raises ValueError when it isn't
    sold, PlanRefused when buying it would replace Lifetime."""
    amount = plans.price_of(tier, term)
    if amount < MIN_AMOUNT:
        raise ValueError(f"{tier} costs less than Razorpay's minimum order.")
    reader = app.ensure(sub)
    if reader.get("term") == "lifetime":
        raise PlanRefused("You have Lifetime: every Gold perk is already yours.")
    return amount


billing: BillingProvider = RazorPayBilling()


@lru_cache
def get_runner() -> SingleThreadedRunner:
    system = System(pipes=[[Bookd, BookdReadModel]])
    runner = SingleThreadedRunner(system, env=get_settings().es_env())
    runner.start()
    return runner


def get_bookd_app() -> Bookd:
    return get_runner().get(Bookd)
