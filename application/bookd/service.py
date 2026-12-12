from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Callable, Protocol, TypeVar

import razorpay
from eventsourcing.application import AggregateNotFoundError, Application
from eventsourcing.persistence import IntegrityError
from eventsourcing.system import SingleThreadedRunner, System

from application.bookd import goodreads, plans, reviews
from application.bookd.goodreads import READING_SHELF, Match
from domain.bookd.aggregate import AdultRequired, QuotaReached, Reader
from domain.bookd.tiers import (
    FREE_TIER,
    LEGACY_V1,
    SOLD_TERMS,
    TERM_DAYS,
    TERMS,
    TIERS,
    add_period,
    legacy_plan,
    plan_of,
    sells,
    v2_plan,
)
from infrastructure.config import get_settings
from infrastructure.persistence.bookd import (
    get_payment_store,
    get_progress_store,
    get_reader_store,
    get_review_store,
)
from infrastructure.persistence.bookd_ops import get_event_store, reader_uid
from infrastructure.persistence.bookd_social import (
    get_comment_store,
    get_lend_store,
    get_report_store,
    get_snippet_store,
)
from infrastructure.projections.bookd import BookdReadModel

__all__ = [
    "AdultRequired",
    "Bookd",
    "OrderRefused",
    "PaymentRejected",
    "PlanRefused",
    "PaymentUnavailable",
    "QuotaReached",
    "billing",
    "get_bookd_app",
]

T = TypeVar("T")



class PlanRefused(Exception):
    """A plan change the member can't make, e.g. one that would throw away something paid for.
    `reason` says which, for the app to branch on."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _day(iso: str) -> str:
    """"2027-01-12T..." -> "12 January 2027"."""
    d = datetime.fromisoformat(iso)
    return f"{d.day} {d:%B %Y}"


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

    # --- plans ---

    def apply_plan(self, sub: str, tier: str) -> dict:
        """Move to a free plan (Casual) at once; paid plans go through buy_plan after payment. The
        billing provider checks the rules first (check_change)."""
        if sells(tier):
            raise ValueError(f"{tier} is a paid plan: use buy_plan.")
        reader = self.ensure(sub)
        if reader.get("term") == "lifetime":
            raise PlanRefused("lifetime", "Your plan is yours for life: there's nothing to change.")
        self._retry(sub, lambda r: r.set_plan(tier, None, None))
        return get_reader_store().get_by_sub(sub)

    def buy_plan(self, sub: str, tier: str, term: str = "monthly") -> dict:
        """Grant a paid plan once its payment checks out. Buying the plan you're on for a month or a
        year adds the new period to what's left of it; anything else starts now. Lifetime has no end."""

        def grant(r: Reader) -> None:
            if term == "lifetime":
                r.set_plan(tier, None, "lifetime")
                return
            now = _now()
            start = now
            if r.tier == tier and r.renews_at and r.term != "lifetime":
                current = datetime.fromisoformat(r.renews_at)
                if current > now:
                    start = current
            r.set_plan(tier, (start + timedelta(days=TERM_DAYS[term])).isoformat(), term)

        self._retry(sub, grant)
        return get_reader_store().get_by_sub(sub)

    # --- age, public profile, author mode, reading status ---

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

    def set_share_reading(self, sub: str, on: bool) -> dict:
        """Whether "is reading" snippets go out for this member (social.reading_started reads it)."""
        self._retry(sub, lambda r: r.set_share_reading(on))
        return get_reader_store().get_by_sub(sub)

    # --- Library ---

    def add_to_list(self, sub: str, book: str, e: plans.Effective | None = None) -> int:
        """Add `book` to the member's library. Returns books added this month. Free when it's in the
        library already or was added earlier this month; otherwise it spends one of this month's
        books (in a Duo or Family, one of the group's), and raises QuotaReached when none are left.

        Never checks a child's approval: the routes do, and the owner's approve route calls this to
        add the book."""
        e = e or plans.effective(self.ensure(sub))
        period = add_period()
        return self._retry(sub, lambda r: r.add_book(book, period, _now().isoformat(), e.allowance))

    def remove_from_list(self, sub: str, book: str) -> None:
        self._retry(sub, lambda r: r.remove_from_list(book))

    def save_progress(
        self, sub: str, book: str, chapter_idx: int, paragraph: int
    ) -> bool:
        """True when this is the member's first place in the book."""
        # Not an event: see domain/bookd/aggregate.py.
        return bool(get_progress_store().put(sub, book, chapter_idx, paragraph))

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
        e: plans.Effective | None = None,
        blocked: bool = False,
    ) -> dict:
        """Apply a Goodreads import (application/bookd/goodreads.py): reviews for rated or
        reviewed books, the Library for books on `shelves`, Reading now for currently-reading.

        Shelved books spend this month's books in goodreads.adds_order until none are left; the
        rest are skipped. `blocked`: a child whose adds wait for approval, who gets no adds.
        Progress rows are written straight to the store, so they never post a reading status."""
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

        ordered = goodreads.adds_order(matches, shelves)
        e = e or plans.effective(self.ensure(sub))
        period = add_period()
        now = _now().isoformat()

        def save_all(r: Reader) -> tuple[int, int]:
            fits, over = goodreads.split_adds(
                ordered,
                in_library=r.in_list,
                free=lambda slug: slug in r.adds.get(period, []),
                left=e.left(r.adds_used(period)),
                blocked=blocked,
            )
            new = [m for m in fits if not r.in_list(m.slug)]
            # Oldest first, so the Library ends up newest first as Goodreads had it.
            for m in sorted(new, key=lambda m: m.row.date or ""):
                r.add_book(m.slug, period, m.row.date or now, e.allowance)
            return len(new), len(over)

        listed, skipped = self._retry(sub, save_all) if ordered else (0, 0)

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
            "added": listed,
            "skipped": skipped,
        }

    def deactivate(self, sub: str) -> None:
        """Hide the member until they sign in again: their profile and author page (see social),
        reviews, snippets and comments. Their plan, Library and places stay. Published books are
        the studio's to hide (studio.hide_owner)."""
        self._retry(sub, lambda r: r.deactivate(_now().isoformat()))
        self._set_hidden(sub, True)

    def reactivate(self, sub: str) -> dict:
        """Undo deactivate, if they were. Returns the member's read doc."""
        doc = self.ensure(sub)
        if not doc.get("deactivated_at"):
            return doc
        self._retry(sub, lambda r: r.reactivate())
        self._set_hidden(sub, False)
        return get_reader_store().get_by_sub(sub)

    @staticmethod
    def _set_hidden(sub: str, hidden: bool) -> None:
        get_review_store().set_hidden(sub, hidden)
        get_snippet_store().set_hidden(sub, hidden)
        get_comment_store().set_hidden(sub, hidden)

    def erase(self, sub: str) -> None:
        """Forget the member's bookd data: plan, list, progress, reviews and usage stats, and
        through social.erase_member their snippets, comments, reactions, follows, blocks, add
        requests and family. Reports they sent stay for the moderation record, without their name,
        and so does a suspension. The month's adds stay spent."""
        # Imported here: social imports queries, which imports plans.
        from application.bookd import social

        get_progress_store().delete_all(sub)
        get_review_store().delete_all(sub)
        get_event_store().delete_uid(reader_uid(sub))
        social.erase_member(sub)
        # Both are safe to repeat if erase_member does them too. Claimed lends may still be running.
        get_lend_store().delete_all(sub)
        get_report_store().forget_reporter(sub)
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


class OrderRefused(Exception):
    """A good payment proof for an order bookd won't grant. `reason`: order_expired (made before
    plans v2 and too old) or order_used (granted to someone else already)."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


# Razorpay refuses orders under ₹1.
MIN_AMOUNT = 100
# Orders from before plans v2 carry no "v" note. They're honoured this long after Razorpay made them:
# signatures never expire, and orders verified before the deploy aren't in PaymentStore, so this
# window is what stops them being replayed.
LEGACY_ORDER_SECONDS = 2 * 3600


class BillingProvider(Protocol):
    def change_tier(self, app: Bookd, sub: str, tier: str, term: str = "monthly") -> tuple[dict, dict | None]:
        """Returns the member's read doc and what the app's checkout modal needs (None when
        no payment step: the plan changed at once). Raises PlanRefused."""
        ...

    def confirm(
        self, app: Bookd, sub: str, order_id: str, payment_id: str, signature: str
    ) -> dict:
        """Checks what the checkout modal handed back and grants the plan the order was for.
        Returns the member's read doc. Raises PaymentRejected and OrderRefused."""
        ...


def check_change(app: Bookd, sub: str, tier: str, term: str = "monthly") -> dict:
    """The rules for moving to `tier` for `term`, checked before any order exists. Returns the
    member's read doc; raises PlanRefused."""
    t = TIERS[tier]  # type: ignore[index]
    reader = app.ensure(sub)
    if t.adults_only and not reader.get("adult_confirmed_at"):
        raise PlanRefused("age_unconfirmed", f"A {t.name} is for two adults. Confirm you're 18 or over first.")
    own, own_group = plan_of(reader)
    if reader.get("term") == "lifetime":
        # Lifetime only moves up, for life: anything shorter would lapse into Casual.
        if term != "lifetime" or t.rank <= TIERS[own].rank:
            raise PlanRefused(
                "lifetime",
                f"You have {TIERS[own].name} for life. You can move up to a bigger plan for life and pay only the difference.",
            )
    if own_group and not t.group:
        # Imported here: sharing imports plans and queries.
        from application.bookd import sharing

        if not sharing.can_drop_family(sub):
            raise PlanRefused(
                "family_has_members",
                f"Your {TIERS[own].name} still has members. Remove them before you pick a plan for one person.",
            )
    if own_group and t.group and tier != own:
        from application.bookd import sharing

        why = sharing.why_not_group(sub, t.seats, adults_only=t.adults_only)
        if why:
            raise PlanRefused(*why)
    if t.price == 0 and own != FREE_TIER and plans.own_active(reader) and reader.get("term") != "lifetime":
        # Casual now would throw away the days left on the paid plan.
        until = f"runs until {_day(reader['renews_at'])}" if reader.get("renews_at") else "is still running"
        raise PlanRefused("paid_plan", f"Your plan {until}, then moves to {t.name} by itself.")
    return reader


def check_purchase(reader: dict, tier: str, term: str = "monthly") -> int:
    """The price of one term of `tier`, in paise. A member with Lifetime moving up pays the
    difference between the two Lifetime prices. Raises ValueError when it isn't sold."""
    amount = plans.price_of(tier, term)
    if term == "lifetime" and reader.get("term") == "lifetime":
        amount -= TIERS[plan_of(reader)[0]].price_for("lifetime")
    if amount < MIN_AMOUNT:
        raise ValueError(f"{tier} costs less than Razorpay's minimum order.")
    return amount


def order_grant(notes: dict, created_at: int | None, now: datetime | None = None) -> dict:
    """What an order's notes grant: {tier, term}. Orders with v "2" carry v2 ids.
    Older ones map through LEGACY_V1 and keep their term, but only within LEGACY_ORDER_SECONDS of
    being made. Raises PaymentRejected for notes bookd didn't write, OrderRefused when too old."""
    if notes.get("v") == "2":
        # A draft of plans v2 wrote family and duo flags beside its ids; v2_plan reads them.
        tier = v2_plan(notes.get("tier"), notes.get("family") == "1", notes.get("duo") == "1")
        term = notes.get("term") or "monthly"
        if not sells(tier, term):
            raise PaymentRejected("That order isn't for a bookd plan.")
        return {"tier": tier, "term": term}
    try:
        made = datetime.fromtimestamp(int(created_at), timezone.utc)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError, OSError):
        made = None
    if made is None or ((now or _now()) - made).total_seconds() > LEGACY_ORDER_SECONDS:
        raise OrderRefused("order_expired", "That order has expired. If you paid for it, write to us.")
    stored = notes.get("tier")
    tier = legacy_plan(stored)
    if stored not in LEGACY_V1 or tier == FREE_TIER:
        raise PaymentRejected("That order isn't for a bookd plan.")
    term = notes.get("term") or "monthly"  # orders from before terms were all monthly
    return {"tier": tier, "term": term if term in TERMS else "monthly"}


def grant_order(app: Bookd, sub: str, order_id: str, payment_id: str, grant: dict) -> dict:
    """Record the order, then grant it. Returns the member's read doc. The same member confirming an
    order recorded already gets their doc as it is (their first answer may have been lost); anyone
    else gets OrderRefused. A plan for one person bought while people joined the owner's group
    during checkout is still granted: that group stops giving them anything until it's bought again."""
    store = get_payment_store()
    if not store.record(order_id, sub, payment_id, grant):
        if (store.get(order_id) or {}).get("sub") == sub:
            return app.ensure(sub)
        raise OrderRefused("order_used", "That order was used already.")
    try:
        return app.buy_plan(sub, grant["tier"], grant["term"])
    except Exception:
        store.forget(order_id)
        raise


class RazorPayBilling:
    """Razorpay Orders: change_tier makes an order, the app opens Razorpay Checkout's modal with
    its id, and confirm grants the plan once the payment signature checks out."""

    def _client(self) -> razorpay.Client:
        settings = get_settings()
        return razorpay.Client(auth=(settings.razorpay_id, settings.razorpay_secret))

    def change_tier(self, app, sub, tier, term="monthly"):
        if tier not in TIERS:
            raise ValueError(f"There's no plan called {tier}.")
        if term not in SOLD_TERMS:
            raise ValueError(f"Plans are sold monthly, yearly or for life, not {term}.")
        reader = check_change(app, sub, tier, term)
        if not sells(tier, term):
            # Casual has no term: it applies at once.
            return app.apply_plan(sub, tier), None
        amount = check_purchase(reader, tier, term)
        t = TIERS[tier]
        try:
            order = self._client().order.create(
                {
                    "amount": amount,
                    "currency": t.currency,
                    # Razorpay caps receipts at 40 characters, so the member goes in notes.
                    "receipt": f"bookd-{tier}-{term[0]}-{int(_now().timestamp())}",
                    # Note values are strings. v "2" marks v2 ids: an order without it is from before.
                    "notes": {"app": "bookd", "sub": sub, "tier": tier, "term": term, "v": "2"},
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
            order = client.order.fetch(order_id)
        except razorpay.errors.BadRequestError:
            raise PaymentRejected("We couldn't find that order.")
        except Exception as exc:
            raise PaymentUnavailable(str(exc)) from exc
        notes = order.get("notes") or {}
        if notes.get("sub") != sub:
            raise PaymentRejected("That payment was for a different account.")
        grant = order_grant(notes, order.get("created_at"))
        return grant_order(app, sub, order_id, payment_id, grant)


billing: BillingProvider = RazorPayBilling()


@lru_cache
def get_runner() -> SingleThreadedRunner:
    system = System(pipes=[[Bookd, BookdReadModel]])
    runner = SingleThreadedRunner(system, env=get_settings().es_env())
    runner.start()
    return runner


def get_bookd_app() -> Bookd:
    return get_runner().get(Bookd)
