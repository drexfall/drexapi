"""What bookd's authors earn. An author picks one way for each published book:

  price   the author sets a price, readers buy the book in the Marketplace, and the author gets a share of
          each sale (prices.author_share). A book added with a plan's monthly books isn't a sale.
  views   each view pays the author a set amount (prices.view_rate). A view is a member reading past the
          free chapters, counted once a day for each reader and book.

A book with neither earns nothing, and isn't for sale (prices.price_of). Before their first book can earn,
an author has to meet the criteria in _criteria, and the book itself has to be published and not switched
off by an admin, who read it against the content guidelines before it went out.

Views are counted here from the place a reader saves (viewed), never from usage events: those are sent by
the app, only by readers who agreed to share them, and they expire. Loading a chapter doesn't count either,
because the reader loads the next ones ahead and a download loads them all.

bookd has no way to send money, so an admin pays each author by hand and writes it down (record). Everything
is behind the admins' switch (prices.earnings_on), off by default. docs/author-earnings.md in the app's repo
has the whole of it.
"""

import calendar
import hashlib
import logging
from datetime import datetime, timezone
from typing import Literal

from application.bookd import prices, queries, sharing, social, studio
from application.bookd.studio import StudioConflict, StudioInvalid
from domain.bookd.tiers import PREVIEW_CHAPTERS
from infrastructure.persistence.accounts import get_profile_store
from infrastructure.persistence.bookd import get_catalog_store, get_reader_store
from infrastructure.persistence.bookd_earnings import get_earning_store
from infrastructure.persistence.bookd_ops import reader_uid
from infrastructure.persistence.bookd_social import get_suspension_store

log = logging.getLogger(__name__)

# What an author needs before any of their books can earn: more than 2 books out, and an account this old.
BOOKS_NEEDED = 3
MONTHS_NEEDED = 6
# How many months the author's chart goes back.
MONTHS_SHOWN = 12
NOTE_MAX = 200
# The most one correction can move, so a slipped digit doesn't go far.
CORRECTION_MAX = 10_000_000

How = Literal["price", "views"]


class EarningsInvalid(ValueError):
	"""An entry an admin can't make (400)."""


# --- who can earn ---


def _months_after(at: str, months: int) -> datetime:
	"""The same day `months` later, or the last day of that month when it's shorter."""
	d = datetime.fromisoformat(at)
	year, month = divmod(d.year * 12 + d.month - 1 + months, 12)
	return d.replace(year=year, month=month + 1, day=min(d.day, calendar.monthrange(year, month + 1)[1]))


def _criteria(reader: dict, published: int) -> dict:
	"""What the author has of what it takes. `published`: their books that readers can open now."""
	old_enough_at = _months_after(reader["created_at"], MONTHS_NEEDED)
	adult = bool(reader.get("adult_confirmed_at"))
	old_enough = datetime.now(timezone.utc) >= old_enough_at
	return {
		"adult": adult,
		"published": published,
		"published_needed": BOOKS_NEEDED,
		"joined_at": reader["created_at"],
		"months_needed": MONTHS_NEEDED,
		"old_enough_at": old_enough_at.isoformat(),
		"old_enough": old_enough,
		"met": adult and published >= BOOKS_NEEDED and old_enough,
	}


def _missing(c: dict) -> str:
	out = []
	if not c["adult"]:
		out.append("confirm you're 18 or over")
	short = c["published_needed"] - c["published"]
	if short > 0:
		out.append(f"publish {short} more book{'' if short == 1 else 's'}")
	if not c["old_enough"]:
		day = datetime.fromisoformat(c["old_enough_at"])
		out.append(f"wait until {day.day} {day:%B %Y}, when your account is {MONTHS_NEEDED} months old")
	return "; ".join(out)


# --- how a book earns ---


def choose(sub: str, mid: str, how: How | None, price: int | None = None) -> dict:
	"""Set how one of the author's books earns, or stop it with None. The criteria are for a book that
	starts to earn: one that already does keeps going, and its author can always change its price, switch
	it to the other way or stop. Raises StudioNotFound, StudioInvalid and StudioConflict."""
	doc = studio._mine(sub, mid)
	book = studio._catalog_book(doc)
	if how is None:
		if book and book.get("earns"):
			_set(book, None, None)
		return overview(sub)
	if not prices.earnings_on():
		raise StudioConflict("earnings_off", "Books can't earn on bookd right now.")
	if not doc.get("live") or book is None or book.get("disabled"):
		raise StudioConflict("not_live", "Publish this book before you pick how it earns.")
	if not book.get("earns"):
		c = _criteria(get_reader_store().get_by_sub(sub), _published(studio._store().by_owner(sub)))
		if not c["met"]:
			raise StudioConflict("not_eligible", f"Before your books can earn: {_missing(c)}.")
	if how == "price":
		if not prices.market_enabled():
			raise StudioConflict("market_off", "The Marketplace is closed, so books can't be sold right now.")
		if price is None:
			raise StudioInvalid("Give it a price.")
		try:
			prices.check(price)
		except prices.PriceInvalid as exc:
			raise StudioInvalid(str(exc)) from exc
	elif not _long_enough(book):
		raise StudioConflict("too_short", f"Views count from chapter {PREVIEW_CHAPTERS + 1}, and this book ends before that.")
	_set(book, how, price if how == "price" else None)
	return overview(sub)


def _set(book: dict, how: How | None, price: int | None) -> None:
	get_catalog_store().update_book(book["slug"], {"earns": how, "price": price})
	queries.refresh_books()


def _long_enough(book: dict) -> bool:
	"""Whether it has chapters past the free ones, where views count."""
	return book.get("chapter_count", 0) > PREVIEW_CHAPTERS


def _published(docs: list[dict]) -> int:
	return sum(1 for d in docs if studio.card(d)["live"])


# --- a sale ---


def terms(book: dict) -> dict | None:
	"""Who a sale of `book` pays, and their share, for the order to keep: what they get is settled when the
	reader starts to pay, whatever changes before the payment comes in. None for a book bookd brought in."""
	author = studio.owner_of(book["slug"]) if book.get("manuscript") else None
	if author is None:
		return None
	return {"sub": author, "book": book["manuscript"], "title": book["title"], "share": prices.author_share()}


def sold(order: str, lines: list[dict]) -> None:
	"""Credit the authors whose books a paid order was for (market.grant). Safe to run twice."""
	for x in lines:
		t = x.get("author")
		if t:
			book = {"id": t["book"], "slug": x["book"], "title": t["title"]}
			get_earning_store().sale(t["sub"], order, x["to"], book, x["price"], t["share"], x["price"] * t["share"] // 100)


# --- a view ---


def paid_by_view(slug: str) -> dict | None:
	"""The book, while a view of it pays its author. Cheap: it's asked each time a place is saved."""
	if not prices.earnings_on():
		return None
	b = queries._books_by_slug().get(slug)
	return b if b and b.get("manuscript") and b.get("earns") == "views" and not b.get("disabled") else None


def viewed(sub: str, slug: str, idx: int) -> None:
	"""A member saved their place in chapter `idx`: a view, unless they've had one of this book today, can't
	open that chapter, or are its author or in the author's Duo or Family. Run after the reply is sent. It
	never raises: a view that isn't counted mustn't cost a reader their place."""
	try:
		book = paid_by_view(slug)
		if book is None or idx < PREVIEW_CHAPTERS:
			return
		store, uid = get_earning_store(), reader_uid(sub)
		if store.marked(uid, slug):
			return
		if queries.chapter_lock(queries.access_for(get_reader_store().get_by_sub(sub), slug), idx) is not None:
			return
		author = studio.owner_of(slug)
		if author is None or sub == author or sub in sharing.group_of(author):
			return
		if store.mark(uid, slug):
			store.view(author, {"id": book["manuscript"], "slug": slug, "title": book["title"]}, prices.view_rate())
	except Exception:
		log.exception("earnings: couldn't count a view of %s", slug)


# --- what an author sees ---

_FIELDS = {"sale": "sales", "views": "views"}


def _nothing() -> dict:
	return {"sales": 0, "sales_amount": 0, "views": 0, "views_amount": 0}


def _add(to: dict, row: dict) -> None:
	name = _FIELDS[row["kind"]]
	to[name] += row["n"]
	to[f"{name}_amount"] += row["amount"]


def _balance(rows: list[dict]) -> dict:
	"""Corrections count as earned, so what's owed is always what was earned less what was paid. They're also
	given on their own: the months and the books only have sales and views."""
	paid = -sum(r["amount"] for r in rows if r["kind"] == "payout")
	earned = sum(r["amount"] for r in rows if r["kind"] != "payout")
	corrected = sum(r["amount"] for r in rows if r["kind"] == "correction")
	return {"owed": earned - paid, "earned": earned, "corrected": corrected, "paid": paid}


def _last_months(n: int) -> list[str]:
	"""The last `n` months, oldest first: "2026-12"."""
	now = datetime.now(timezone.utc)
	at = now.year * 12 + now.month - 1
	return [f"{i // 12:04d}-{i % 12 + 1:02d}" for i in range(at - n + 1, at + 1)]


def overview(sub: str) -> dict:
	"""Everything on the author's Earnings page but the statement: what they're owed, whether they can earn,
	each month, and each book that's published or has earned something."""
	docs = studio._store().by_owner(sub)
	store = get_earning_store()
	rows = store.sums(("kind", "book", "month"), sub)
	window = _last_months(MONTHS_SHOWN)
	months = {m: {"month": m, **_nothing()} for m in window}
	totals: dict[str, dict] = {}
	by_month: dict[str, dict[str, int]] = {}
	for r in rows:
		if r["kind"] not in _FIELDS:
			continue
		_add(totals.setdefault(r["book"], _nothing()), r)
		if r["month"] in months:
			_add(months[r["month"]], r)
			mine = by_month.setdefault(r["book"], dict.fromkeys(window, 0))
			mine[r["month"]] += r["amount"]

	def row(mid: str, of: dict) -> dict:
		return {"id": mid, **of, **totals.get(mid, _nothing()), "months": list(by_month.get(mid, dict.fromkeys(window, 0)).values())}

	books = []
	for d in docs:
		c = studio.card(d)
		if not (c["live"] or c["taken_down"] or d["id"] in totals):
			continue
		book = studio._catalog_book(d) or {}
		books.append(row(d["id"], {
			"title": d["title"], "cover_url": d.get("cover_url"), "live": c["live"], "taken_down": c["taken_down"], "deleted": False,
			"how": book.get("earns") or None, "price": book.get("price") or None, "long_enough": _long_enough(book),
		}))
	here = {d["id"] for d in docs}
	for mid in totals.keys() - here:
		books.append(row(mid, {
			"title": store.title(sub, mid), "cover_url": None, "live": False, "taken_down": False, "deleted": True,
			"how": None, "price": None, "long_enough": False,
		}))
	return {
		"enabled": prices.earnings_on(),
		"market_open": prices.market_enabled(),
		"currency": prices.CURRENCY,
		"share": prices.author_share(),
		"view_rate": prices.view_rate(),
		"payout_min": prices.payout_min(),
		"price_min": prices.PRICE_MIN,
		"price_max": prices.PRICE_MAX,
		"free_chapters": PREVIEW_CHAPTERS,
		"criteria": _criteria(get_reader_store().get_by_sub(sub), sum(1 for b in books if b["live"])),
		**_balance(rows),
		"months": list(months.values()),
		"books": books,
	}


def has_page(sub: str) -> bool:
	"""Whether the studio shows this author an Earnings page: while authors can earn, and for good once
	they've earned something."""
	return prices.earnings_on() or get_earning_store().any(sub)


def statement(sub: str, offset: int, limit: int, names: bool = False) -> dict:
	"""The author's ledger, newest first: each sale, each book's views by the month, and each payment. `names`
	adds which admin wrote a payment down, for the admin panel."""
	rows, total = get_earning_store().page(sub, offset, limit)
	return {
		"total": total,
		"currency": prices.CURRENCY,
		"lines": [
			{
				# The stored id has the buyer's sub in it.
				"id": hashlib.sha256(r["id"].encode()).hexdigest()[:16],
				"kind": r["kind"],
				"at": r["at"],
				"month": r["month"],
				"title": r.get("title"),
				"n": r.get("n"),
				"price": r.get("price"),
				"share": r.get("share"),
				"amount": r["amount"],
				"note": r.get("note"),
				"by": social.person(r["by"])["name"] if names and r.get("by") else None,
			}
			for r in rows
		],
	}


# --- the admins' side ---


def _balances() -> dict[str, dict]:
	"""{author: owed, earned, paid} for everyone in the ledger."""
	rows: dict[str, list[dict]] = {}
	for r in get_earning_store().sums(("sub", "kind")):
		rows.setdefault(r["sub"], []).append(r)
	return {sub: _balance(of) for sub, of in rows.items()}


def waiting() -> int:
	"""How many authors are owed enough to be paid."""
	least = prices.payout_min()
	return sum(1 for b in _balances().values() if b["owed"] >= least)


def _author_row(reader: dict, balance: dict, suspended: bool) -> dict:
	profile = get_profile_store().get_by_sub(reader["sub"]) or {}
	return {
		"id": reader["id"],
		"name": profile.get("display_name"),
		"username": profile.get("username"),
		"email": profile.get("email"),
		"suspended": suspended,
		**balance,
	}


def authors(due: bool, offset: int, limit: int) -> dict:
	"""Authors who have earned something, the most owed first. `due`: only those owed enough to be paid."""
	least = prices.payout_min()
	every = [(sub, b) for sub, b in _balances().items() if not due or b["owed"] >= least]
	every.sort(key=lambda x: (-x[1]["owed"], x[0]))
	page = every[offset : offset + limit]
	readers = get_reader_store().get_many_by_sub([sub for sub, _ in page])
	held = get_suspension_store().among([sub for sub, _ in page])
	return {
		"total": len(every),
		"currency": prices.CURRENCY,
		"payout_min": least,
		"authors": [_author_row(readers[sub], b, sub in held) for sub, b in page if sub in readers],
	}


def _author(rid: str) -> dict | None:
	return get_reader_store().get(rid)


def author(rid: str) -> dict | None:
	"""One author for an admin: their account, what they're owed and what their books earned. None when no
	member has that id."""
	reader = _author(rid)
	if reader is None:
		return None
	sub = reader["sub"]
	o = overview(sub)
	return {
		**_author_row(reader, {k: o[k] for k in ("owed", "earned", "corrected", "paid")}, sub in get_suspension_store().among([sub])),
		**{k: o[k] for k in ("currency", "payout_min", "criteria", "months", "books")},
	}


def author_statement(rid: str, offset: int, limit: int) -> dict | None:
	reader = _author(rid)
	return None if reader is None else statement(reader["sub"], offset, limit, names=True)


def record(rid: str, kind: Literal["payout", "correction"], amount: int, note: str, key: str, by: str) -> tuple[dict, bool] | None:
	"""Write down that an author was paid `amount`, or put their balance right by `amount`, up or down.
	`key` is the app's own id for this entry, so one that's sent twice is written once. Returns the author
	and whether this wrote anything; None when no member has that id. Raises EarningsInvalid."""
	reader = _author(rid)
	if reader is None:
		return None
	sub, note = reader["sub"], " ".join(note.split())
	if not note or len(note) > NOTE_MAX:
		raise EarningsInvalid(f"Add a note of up to {NOTE_MAX} characters: a payment reference, or why the balance changes.")
	store = get_earning_store()
	if store.entered(sub, key):
		return author(rid), False
	if kind == "payout":
		owed = _balance(store.sums(("kind",), sub))["owed"]
		if amount < 1:
			raise EarningsInvalid("A payment is more than nothing.")
		if amount > owed:
			raise EarningsInvalid(f"They're owed {prices.show(max(owed, 0))}. A payment can't be more than that.")
		amount = -amount
	elif amount == 0 or abs(amount) > CORRECTION_MAX:
		raise EarningsInvalid(f"A correction moves the balance up or down by at most {prices.show(CORRECTION_MAX)}.")
	wrote = store.entry(sub, key, kind, amount, note, by)
	return author(rid), wrote
