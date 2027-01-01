import hashlib
import hmac
import json
import logging
import time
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
    RAZORPAY_PERIODS,
    RECURRING_TERMS,
    SOLD_TERMS,
    SUBSCRIPTION_CYCLES,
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
    get_razorpay_plan_store,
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

log = logging.getLogger(__name__)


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
                # Nothing renews a plan for life. grant_order cancels the subscription at Razorpay.
                if r.auto_renew:
                    r.set_subscription(r.subscription_id, r.subscription_created_at, False)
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

    def renew_plan(
        self, sub: str, tier: str, term: str, renews_at: str, subscription_id: str, created_at: int
    ) -> dict:
        """A charge of the member's Razorpay Subscription went through: the plan runs until
        `renews_at`, the end of the period Razorpay charged for, and renews then."""

        def grant(r: Reader) -> None:
            r.set_plan(tier, renews_at, term)
            r.set_subscription(subscription_id, created_at, True)

        self._retry(sub, grant)
        return get_reader_store().get_by_sub(sub)

    def set_subscription(
        self, sub: str, subscription_id: str | None, created_at: int | None, auto_renew: bool
    ) -> dict:
        """Which Razorpay Subscription renews the plan, and whether it will charge again. The plan
        itself doesn't change."""
        self._retry(sub, lambda r: r.set_subscription(subscription_id, created_at, auto_renew))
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

        Never checks whether they have to ask first (sharing.approval_for): the routes do, and
        approving an ask calls this to add the book."""
        e = e or plans.effective(self.ensure(sub))
        period = add_period()
        return self._retry(sub, lambda r: r.add_book(book, period, _now().isoformat(), e.allowance))

    def buy_book(self, sub: str, book: str, order: str) -> None:
        """Put a book that `order` paid for in the member's library, for them to keep. It never counts
        against a month's books. Buying it again changes nothing."""
        self._retry(sub, lambda r: r.buy_book(book, _now().isoformat(), order))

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
        rest are skipped. `blocked`: someone who has to ask before they add a book, who gets none.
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
                free=lambda slug: slug in r.adds.get(period, []) or slug in r.bought,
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
        requests, cart and family. Books they bought go with their list. Reports they sent stay for
        the moderation record, without their name, and so does a suspension. The month's adds stay
        spent."""
        # Imported here: social imports queries, which imports plans.
        from application.bookd import social

        # First, so a member whose renewals can't be stopped keeps their data and can try again.
        stop_renewals(self, sub)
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
# The `kind` note on an order for books. Plan orders have none.
BOOKS_ORDER = "books"
# Orders from before plans v2 carry no "v" note. They're honoured this long after Razorpay made them:
# signatures never expire, and orders verified before the deploy aren't in PaymentStore, so this
# window is what stops them being replayed.
LEGACY_ORDER_SECONDS = 2 * 3600


class BillingProvider(Protocol):
    def change_tier(self, app: Bookd, sub: str, tier: str, term: str = "monthly") -> tuple[dict, dict | None]:
        """Returns the member's read doc and what the app's checkout modal needs (None when
        no payment step: the plan changed at once). Monthly and yearly plans are subscriptions;
        Lifetime is one order. Raises PlanRefused."""
        ...

    def confirm(
        self,
        app: Bookd,
        sub: str,
        order_id: str | None,
        payment_id: str,
        signature: str,
        subscription_id: str | None = None,
    ) -> dict:
        """Checks what the checkout modal handed back (for an order or a subscription) and grants
        the plan it was for. Returns the member's read doc. Raises PaymentRejected and OrderRefused."""
        ...

    def order_books(self, sub: str, amount: int, currency: str) -> dict:
        """An order for books from the Marketplace: {order_id, key_id, amount, currency}. What it's for
        is market.py's to keep. Raises PaymentUnavailable."""
        ...

    def confirm_books(self, sub: str, order_id: str, payment_id: str, signature: str) -> None:
        """Checks what the checkout modal handed back for an order_books order. Raises
        PaymentRejected."""
        ...

    def cancel(self, app: Bookd, sub: str) -> dict:
        """Stops the member's plan renewing; it runs until renews_at. Returns the member's read doc.
        Raises PlanRefused when nothing renews."""
        ...

    def stop(self, subscription_id: str, at_cycle_end: bool = True) -> None:
        """Stops a subscription charging again. Raises PaymentUnavailable."""
        ...

    def webhook(self, app: Bookd, body: bytes, signature: str) -> None:
        """Applies a signed Razorpay webhook. Raises PaymentRejected for a bad signature."""
        ...


def check_change(app: Bookd, sub: str, tier: str, term: str = "monthly") -> dict:
    """The rules for moving to `tier` for `term`, checked before any order exists. Returns the
    member's read doc; raises PlanRefused."""
    t = TIERS[tier]  # type: ignore[index]
    reader = app.ensure(sub)
    if t.adults_only and not reader.get("adult_confirmed_at"):
        raise PlanRefused("age_unconfirmed", f"A {t.name} is for adults. Confirm you're 18 or over first.")
    own, own_group = plan_of(reader)
    if t.group and not own_group:
        # One Duo or Family at a time: someone in another's leaves it before buying their own.
        from application.bookd import sharing

        theirs = sharing.other_group(sub)
        if theirs:
            raise PlanRefused("in_family", f"You're in someone else's {theirs}. Leave it before you buy a {t.name}.")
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

        why = sharing.why_not_group(sub, t.seats, adults_only=t.adults_only, child_controls=t.child_controls)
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
    during checkout is still granted: that group stops giving them anything until it's bought again.
    Lifetime cancels the subscription that renewed the plan before."""
    store = get_payment_store()
    if not store.record(order_id, sub, payment_id, grant):
        if (store.get(order_id) or {}).get("sub") == sub:
            return app.ensure(sub)
        raise OrderRefused("order_used", "That order was used already.")
    before = app.ensure(sub)
    try:
        doc = app.buy_plan(sub, grant["tier"], grant["term"])
    except Exception:
        store.forget(order_id)
        raise
    if grant["term"] == "lifetime" and before.get("auto_renew") and before.get("subscription_id"):
        _stop_quietly(before["subscription_id"])
    return doc


# --- subscriptions (monthly and yearly plans) ---

# Subscription statuses that never charge again.
ENDED = ("cancelled", "completed", "expired")
# A subscription that starts when the member's plan ends needs that to be this far off: Razorpay
# refuses a start_at in the past, and checkout takes a while.
MIN_START_AHEAD = timedelta(minutes=30)
# Just after checkout, Razorpay may not have moved a subscription that starts now to active yet.
ACTIVATION_TRIES = 3
ACTIVATION_WAIT_SECONDS = 1.5


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat()


def renewal_start(reader: dict, tier: str, now: datetime | None = None) -> int | None:
    """When a new subscription to `tier` should first charge, in unix seconds: when the member's own
    plan ends, if it's the same tier and ends far enough off, so they keep the days they paid for
    (as buying the plan you're on always did). None: it charges at checkout and replaces what they
    have now."""
    renews = reader.get("renews_at")
    if plan_of(reader)[0] != tier or reader.get("term") == "lifetime" or not renews:
        return None
    end = datetime.fromisoformat(renews)
    if end - (now or _now()) < MIN_START_AHEAD:
        return None
    return int(end.timestamp())


def subscription_grant(notes: dict) -> dict:
    """What a subscription's notes grant each period: {tier, term}. Raises PaymentRejected for notes
    bookd didn't write. v "3" marks subscriptions; orders carry "2" or nothing."""
    tier, term = notes.get("tier"), notes.get("term")
    if notes.get("app") != "bookd" or notes.get("v") != "3" or not notes.get("sub"):
        raise PaymentRejected("That subscription isn't for a bookd plan.")
    if term not in RECURRING_TERMS or not sells(tier, term):  # type: ignore[arg-type]
        raise PaymentRejected("That subscription isn't for a bookd plan.")
    return {"tier": tier, "term": term}


def _later(a: str | None, b: str) -> bool:
    """Whether ISO time `a` is at or after `b`. None is never."""
    return a is not None and datetime.fromisoformat(a) >= datetime.fromisoformat(b)


def apply_subscription(app: Bookd, entity: dict, payment_id: str | None = None) -> dict:
    """Bring the member's plan in line with their Razorpay Subscription `entity`, as verify or a
    webhook saw it. Returns the member's read doc. Raises PaymentRejected for a subscription bookd
    didn't make.

    Webhooks come late, twice and out of order, so this is safe to repeat:
    - active, with a period that ends after the plan's renews_at: the plan runs to the end of that
      period and renews. An earlier period changes nothing.
    - authenticated: it starts later (start_at, when the plan the member has ends); it renews the
      plan from then.
    - halted (every retry of a charge failed), cancelled, completed or expired: the plan stops
      renewing and runs until renews_at.
    - created, pending (Razorpay retries the charge; RENEWAL_GRACE_DAYS covers it), paused: nothing.
    A subscription that replaces another cancels it. One older than the member's own is stopped,
    and so is any once they have Lifetime: neither changes their plan."""
    notes = entity.get("notes") or {}
    grant = subscription_grant(notes)
    sub = notes["sub"]
    sid = entity["id"]
    created = int(entity.get("created_at") or 0)
    status = entity.get("status")
    reader = app.ensure(sub)
    current = reader.get("subscription_id")

    stale = current and current != sid and (reader.get("subscription_created_at") or 0) > created
    if stale or reader.get("term") == "lifetime":
        if status not in ENDED:
            _stop_quietly(sid)
        return reader
    previous = current if current and current != sid and reader.get("auto_renew") else None

    if status == "active" and entity.get("current_end"):
        renews = _iso(entity["current_end"])
        if current == sid and _later(reader.get("renews_at"), renews):
            return reader
        doc = app.renew_plan(sub, grant["tier"], grant["term"], renews, sid, created)
        if payment_id:
            # For the record: renews_at comes from Razorpay, so a charge applied twice adds nothing.
            get_payment_store().record(payment_id, sub, payment_id, {**grant, "subscription_id": sid})
    elif status == "authenticated":
        if current == sid:
            return reader
        doc = app.set_subscription(sub, sid, created, True)
    elif status == "halted" or status in ENDED:
        if current == sid and reader.get("auto_renew"):
            return app.set_subscription(sub, sid, created, False)
        return reader
    else:
        return reader
    if previous:
        _stop_quietly(previous)
    return doc


def _stop_quietly(subscription_id: str) -> None:
    """billing.stop at the cycle's end, for when the member's request has gone through already: a
    failure is logged for someone to cancel it from Razorpay's dashboard."""
    try:
        billing.stop(subscription_id, at_cycle_end=True)
    except PaymentUnavailable:
        log.exception("couldn't cancel Razorpay subscription %s: cancel it from the dashboard", subscription_id)


def stop_renewals(app: Bookd, sub: str) -> None:
    """Cancel the member's subscription now, before their account goes. Raises PaymentUnavailable,
    so nothing is erased while Razorpay could still charge them."""
    reader = get_reader_store().get_by_sub(sub)
    sid = (reader or {}).get("subscription_id")
    if not sid or not reader.get("auto_renew"):  # type: ignore[union-attr]
        return
    billing.stop(sid, at_cycle_end=False)
    app.set_subscription(sub, sid, reader.get("subscription_created_at"), False)  # type: ignore[union-attr]


class RazorPayBilling:
    """Razorpay Subscriptions for monthly and yearly plans, Orders for Lifetime. change_tier makes
    the subscription or order, the app opens Razorpay Checkout's modal with its id, and confirm
    grants the plan once the payment signature checks out. Renewals, failed charges and
    cancellations arrive as webhooks."""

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
        if term in RECURRING_TERMS:
            # Nothing changes until the first charge (or, for one that starts later, the checkout).
            return reader, self._subscribe(reader, sub, tier, term, amount)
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
            "kind": "order",
            "key_id": get_settings().razorpay_id,
            "order_id": order["id"],
            "subscription_id": None,
            "amount": order["amount"],
            "currency": order["currency"],
            "tier": tier,
            "term": term,
            "starts_at": None,
        }
        # Nothing changes until the payment is confirmed.
        return app.ensure(sub), checkout

    def _plan_id(self, client: razorpay.Client, tier: str, term: str, amount: int, currency: str) -> str:
        """The Razorpay Plan for `tier` each `term` at `amount`, made the first time it's needed."""
        store = get_razorpay_plan_store()
        key = store.key(get_settings().razorpay_id, tier, term, amount, currency)
        found = store.get(key)
        if found:
            return found
        t = TIERS[tier]  # type: ignore[index]
        plan = client.plan.create(
            {
                "period": RAZORPAY_PERIODS[term],  # type: ignore[index]
                "interval": 1,
                "item": {
                    "name": f"bookd {t.name}, {'monthly' if term == 'monthly' else 'yearly'}",
                    "amount": amount,
                    "currency": currency,
                    "description": t.tagline,
                },
                "notes": {"app": "bookd", "tier": tier, "term": term},
            }
        )
        return store.put(key, plan["id"])

    def _subscribe(self, reader: dict, sub: str, tier: str, term: str, amount: int) -> dict:
        own = plan_of(reader)[0]
        if reader.get("auto_renew") and own == tier and reader.get("term") == term and plans.own_active(reader):
            when = f" on {_day(reader['renews_at'])}" if reader.get("renews_at") else ""
            raise PlanRefused("subscribed", f"Your {TIERS[tier].name} plan renews by itself{when}.")
        t = TIERS[tier]  # type: ignore[index]
        start_at = renewal_start(reader, tier)
        client = self._client()
        payload: dict = {
            "total_count": SUBSCRIPTION_CYCLES[term],  # type: ignore[index]
            "quantity": 1,
            # Razorpay sends the member the mandate's notices: before each charge, after it, and
            # when one fails.
            "customer_notify": True,
            # Note values are strings. v "3" marks subscriptions; orders carry "2".
            "notes": {"app": "bookd", "sub": sub, "tier": tier, "term": term, "v": "3"},
        }
        if start_at:
            payload["start_at"] = start_at
        try:
            payload["plan_id"] = self._plan_id(client, tier, term, amount, t.currency)
            subscription = client.subscription.create(payload)
        except Exception as exc:  # the SDK raises requests and razorpay.errors exceptions
            raise PaymentUnavailable(str(exc)) from exc
        return {
            "provider": "razorpay",
            "kind": "subscription",
            "key_id": get_settings().razorpay_id,
            "order_id": None,
            "subscription_id": subscription["id"],
            "amount": amount,
            "currency": t.currency,
            "tier": tier,
            "term": term,
            # The first charge, when it isn't at checkout.
            "starts_at": _iso(start_at) if start_at else None,
        }

    def order_books(self, sub, amount, currency):
        try:
            order = self._client().order.create(
                {
                    "amount": amount,
                    "currency": currency,
                    # Razorpay caps receipts at 40 characters, so the member goes in notes.
                    "receipt": f"bookd-books-{int(_now().timestamp())}",
                    "notes": {"app": "bookd", "sub": sub, "kind": BOOKS_ORDER},
                }
            )
        except Exception as exc:  # the SDK raises requests and razorpay.errors exceptions
            raise PaymentUnavailable(str(exc)) from exc
        return {
            "order_id": order["id"],
            "key_id": get_settings().razorpay_id,
            "amount": order["amount"],
            "currency": order["currency"],
        }

    def confirm_books(self, sub, order_id, payment_id, signature):
        client = self._client()
        order = self._signed_order(client, sub, order_id, payment_id, signature)
        if (order.get("notes") or {}).get("kind") != BOOKS_ORDER:
            raise PaymentRejected("That order isn't for books.")
        self._capture(client, order, payment_id)

    def confirm(self, app, sub, order_id, payment_id, signature, subscription_id=None):
        if subscription_id:
            return self._confirm_subscription(app, sub, subscription_id, payment_id, signature)
        if not order_id:
            raise PaymentRejected("We couldn't confirm that payment.")
        client = self._client()
        order = self._signed_order(client, sub, order_id, payment_id, signature)
        notes = order.get("notes") or {}
        if notes.get("kind") == BOOKS_ORDER:
            raise PaymentRejected("That order isn't for a bookd plan.")
        grant = order_grant(notes, order.get("created_at"))
        self._capture(client, order, payment_id)
        return grant_order(app, sub, order_id, payment_id, grant)

    def _signed_order(self, client: razorpay.Client, sub: str, order_id: str, payment_id: str, signature: str) -> dict:
        """The order a signed payment proof is for. Raises PaymentRejected for a bad signature, or an
        order made for someone else."""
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
        if (order.get("notes") or {}).get("sub") != sub:
            raise PaymentRejected("That payment was for a different account.")
        return order

    def _capture(self, client: razorpay.Client, order: dict, payment_id: str) -> None:
        """Razorpay refunds a payment that is only authorized, so an order is granted only for a
        captured one. Auto-capture usually got there first; otherwise bookd captures it here.
        Raises PaymentRejected for a payment of another order or one that didn't go through."""
        try:
            payment = client.payment.fetch(payment_id)
        except razorpay.errors.BadRequestError:
            raise PaymentRejected("We couldn't find that payment.")
        except Exception as exc:
            raise PaymentUnavailable(str(exc)) from exc
        if payment.get("order_id") != order["id"] or payment.get("amount") != order["amount"]:
            raise PaymentRejected("That payment wasn't for this order.")
        if payment.get("status") == "authorized":
            try:
                payment = client.payment.capture(payment_id, order["amount"], {"currency": order["currency"]})
            except razorpay.errors.BadRequestError:
                # Auto-capture may have captured it in the meantime.
                try:
                    payment = client.payment.fetch(payment_id)
                except Exception as exc:
                    raise PaymentUnavailable(str(exc)) from exc
            except Exception as exc:
                raise PaymentUnavailable(str(exc)) from exc
        if payment.get("status") != "captured":
            raise PaymentRejected("That payment didn't go through.")

    def _confirm_subscription(self, app, sub, subscription_id, payment_id, signature):
        client = self._client()
        try:
            client.utility.verify_subscription_payment_signature(
                {
                    "razorpay_subscription_id": subscription_id,
                    "razorpay_payment_id": payment_id,
                    "razorpay_signature": signature,
                }
            )
        except razorpay.errors.SignatureVerificationError:
            raise PaymentRejected("We couldn't confirm that payment.")
        for i in range(ACTIVATION_TRIES):
            try:
                entity = client.subscription.fetch(subscription_id)
            except razorpay.errors.BadRequestError:
                raise PaymentRejected("We couldn't find that subscription.")
            except Exception as exc:
                raise PaymentUnavailable(str(exc)) from exc
            if (entity.get("notes") or {}).get("sub") != sub:
                raise PaymentRejected("That payment was for a different account.")
            if entity.get("status") != "created" or i == ACTIVATION_TRIES - 1:
                break
            time.sleep(ACTIVATION_WAIT_SECONDS)
        # Still created: the subscription.activated webhook grants the plan, and the app waits for it.
        return apply_subscription(app, entity, payment_id)

    def cancel(self, app, sub):
        reader = app.ensure(sub)
        sid = reader.get("subscription_id")
        if not sid or not reader.get("auto_renew"):
            raise PlanRefused("not_renewing", "Your plan doesn't renew, so there's nothing to cancel.")
        self.stop(sid, at_cycle_end=True)
        return app.set_subscription(sub, sid, reader.get("subscription_created_at"), False)

    def stop(self, subscription_id, at_cycle_end=True):
        client = self._client()
        try:
            status = client.subscription.fetch(subscription_id).get("status")
            if status in ENDED:
                return
            # Only a subscription in a billing cycle can stop at its end; one that hasn't started
            # (authenticated) or is failing (pending, halted) stops now.
            cycle_end = at_cycle_end and status == "active"
            client.subscription.cancel(subscription_id, {"cancel_at_cycle_end": cycle_end})
        except Exception as exc:  # the SDK raises requests and razorpay.errors exceptions
            raise PaymentUnavailable(str(exc)) from exc

    def webhook(self, app, body, signature):
        secret = get_settings().razorpay_webhook_secret
        if not secret:
            raise PaymentUnavailable("RAZORPAY_WEBHOOK_SECRET isn't set.")
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(expected, signature):
            raise PaymentRejected("Bad webhook signature.")
        try:
            event = json.loads(body)
        except ValueError:
            raise PaymentRejected("The webhook isn't JSON.")
        name = event.get("event") or ""
        payload = event.get("payload") or {}
        if name == "order.paid":
            self._order_paid(app, payload)
            return
        entity = (payload.get("subscription") or {}).get("entity")
        if not name.startswith("subscription.") or not entity:
            return
        notes = entity.get("notes") or {}
        if notes.get("app") != "bookd":
            # Another app's subscription on the same Razorpay account.
            return
        payment = (payload.get("payment") or {}).get("entity") or {}
        try:
            apply_subscription(app, entity, payment.get("id") if payment.get("status") == "captured" else None)
        except PaymentRejected:
            log.warning("ignored %s for Razorpay subscription %s: notes %s", name, entity.get("id"), notes)

    def _order_paid(self, app, payload: dict) -> None:
        """order.paid: a Lifetime order, or one for books, was paid and captured. Grants it even when
        the member closed the tab before the app could confirm; granting either twice is a no-op."""
        order = (payload.get("order") or {}).get("entity") or {}
        payment = (payload.get("payment") or {}).get("entity") or {}
        notes = order.get("notes") or {}
        if notes.get("app") != "bookd" or not notes.get("sub"):
            # Another app's order on the same Razorpay account.
            return
        if not order.get("id") or not payment.get("id") or payment.get("status") != "captured":
            return
        try:
            if notes.get("kind") == BOOKS_ORDER:
                # Imported here: market imports this module.
                from application.bookd import market

                market.grant(app, order["id"], payment["id"])
                return
            grant = order_grant(notes, order.get("created_at"))
            grant_order(app, notes["sub"], order["id"], payment["id"], grant)
        except (PaymentRejected, OrderRefused) as exc:
            log.warning("ignored order.paid for Razorpay order %s: %s", order.get("id"), exc)


billing: BillingProvider = RazorPayBilling()


@lru_cache
def get_runner() -> SingleThreadedRunner:
    system = System(pipes=[[Bookd, BookdReadModel]])
    runner = SingleThreadedRunner(system, env=get_settings().es_env())
    runner.start()
    return runner


def get_bookd_app() -> Bookd:
    return get_runner().get(Bookd)
