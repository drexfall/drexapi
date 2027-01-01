"""The Marketplace: the books for sale with their prices, to search, filter and page through; each member's
cart; and getting what's in it. Behind the admins' switch (prices.market_enabled), off by default.

Getting a book puts it in someone's Library. The month's books go first: while the plan has some left,
a book in the cart uses one, as adding it to the Library does, and costs nothing. Past that each book
costs its price, and one Razorpay order pays for the whole cart. A book that was paid for never counts
against a month's books (aggregate.buy_book).

Who can get what:
- Anyone signed in, for themselves.
- Whoever runs a Duo or Family, for the people under them too (sharing.gets_for). Everyone in a group
  draws on the same books, so it makes no difference to the count whose Library a book goes to.
- Someone who has to ask before they use the group's books (sharing.add_rule) can still pay for a book
  themselves, since that takes nothing from the group.
- A child never pays, and one who has to ask has no cart.

A book by one of bookd's authors is here only while its author sells it (prices.price_of), and each sale
pays them their share (earnings.sold). One that isn't for sale still comes with a plan, like any other book.

docs/marketplace.md in the app's repo has the whole of it.
"""

import hashlib
import json
import logging
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from application.bookd import discovery, earnings, plans, prices, queries, sharing
from application.bookd.service import Bookd, PaymentRejected, QuotaReached, billing
from application.bookd.social import member_id, person
from application.bookd.visibility import available, tags_of
from domain.bookd import languages
from infrastructure.config import get_settings
from infrastructure.persistence.bookd import get_payment_store, get_reader_store, get_review_store
from infrastructure.persistence.bookd_market import get_market_store

log = logging.getLogger(__name__)

PAGE = 24
PAGE_MAX = 60
CART_MAX = 50
# An unpaid order is used again for the same cart for this long.
ORDER_HOURS = 12

Sort = Literal["best", "popular", "rating", "title", "newest", "oldest", "cheapest", "dearest"]
# From, up to but not including; None for no end.
Range = tuple[int | None, int | None]

# How the filters group prices (paise), years and ratings.
PRICE_BANDS: tuple[Range, ...] = ((None, 5_000), (5_000, 10_000), (10_000, 20_000), (20_000, 50_000), (50_000, None))
YEAR_BANDS: tuple[Range, ...] = ((None, 1800), (1800, 1850), (1850, 1900), (1900, 1930), (1930, None))
RATINGS_FROM = (90, 80, 70)
# A book's mean rating moves this many readers' worth towards the mean of all books before books are put in
# order by it, so one perfect score doesn't beat a hundred good ones.
RATING_PULL = 5

_GENRE_SLUGS = {g: discovery.genre_slug(g) for g in discovery.GENRES}


class MarketRefused(Exception):
	def __init__(self, reason: str, message: str, status: int = 409):
		super().__init__(message)
		self.reason = reason
		self.status = status


# --- search ---


def _fold(s: str) -> str:
	"""Lower case without accents, so "Bronte" finds "Brontë". Marks that spell a word, like Hindi's vowel
	signs, stay."""
	return "".join(c for c in unicodedata.normalize("NFKD", s) if not "\u0300" <= c <= "\u036f").casefold()


@dataclass(frozen=True)
class _Words:
	title: str
	author: str
	# those, and the book's genres, tags and language
	everything: str


_lock = threading.Lock()
_words_cache: tuple[list[dict] | None, dict[str, _Words]] = (None, {})


def _words() -> dict[str, _Words]:
	"""What search looks through, by slug. Rebuilt when the catalog is read again."""
	global _words_cache
	books = queries._books()
	with _lock:
		if _words_cache[0] is not books:
			out = {}
			for b in books:
				title, author = _fold(b["title"]), _fold(b["author"])
				rest = [*b.get("genres", []), *tags_of(b), *languages.LANGUAGES.get(b.get("language") or "en", ())]
				out[b["slug"]] = _Words(title, author, "\n".join([title, author, *(_fold(x) for x in rest)]))
			_words_cache = (books, out)
		return _words_cache[1]


def _match(w: _Words, q: str, words: list[str]) -> int:
	"""How well a book fits what was typed, 0 when it doesn't: every word has to be somewhere in it."""
	if not all(x in w.everything for x in words):
		return 0
	if w.title == q:
		return 6
	if w.title.startswith(q):
		return 5
	if all(x in w.title for x in words):
		return 4
	if all(x in w.author for x in words):
		return 3
	return 2 if all(x in w.title or x in w.author for x in words) else 1


_RATINGS_TTL = 600
_ratings_cache: tuple[float, dict[str, tuple[float, int]]] | None = None


def _ratings() -> dict[str, tuple[float, int]]:
	"""{slug: (mean rating 0-100, how many)}, at most ten minutes old."""
	global _ratings_cache
	with _lock:
		if _ratings_cache is None or time.monotonic() - _ratings_cache[0] > _RATINGS_TTL:
			_ratings_cache = (time.monotonic(), get_review_store().averages())
		return _ratings_cache[1]


# --- the books ---


@dataclass(frozen=True)
class Filters:
	"""What the Marketplace is narrowed to; as it comes, nothing."""

	q: str = ""
	# genre slugs and language codes: a book fits with any one of them
	genres: frozenset[str] = frozenset()
	languages: frozenset[str] = frozenset()
	# paise
	price: Range = (None, None)
	year: Range = (None, None)
	# a mean rating of at least this
	rating: int = 0
	# leave out what's in the viewer's Library
	not_mine: bool = False


def _within(n: int | None, r: Range) -> bool:
	if r == (None, None):
		return True
	return n is not None and (r[0] is None or n >= r[0]) and (r[1] is None or n < r[1])


def _band(n: int | None, bands: tuple[Range, ...]) -> Range | None:
	return None if n is None else next((r for r in bands if _within(n, r)), None)


def _sorted(books: list[dict], sort: Sort, usual: int, fit: dict[str, int], rated: dict[str, tuple[float, int]]) -> list[dict]:
	"""Popular first, the order the Library's rows use, and any other sort on top of it, so books that are
	level stay in that order."""
	scores, _ = discovery.popularity(None)
	out = discovery.ranked(books, scores, "market", queries._today())
	if sort == "best":
		out.sort(key=lambda b: -fit.get(b["slug"], 0))
	elif sort == "rating":
		every = list(rated.values())
		mean = sum(avg * n for avg, n in every) / sum(n for _, n in every) if every else 0.0

		def pulled(b: dict) -> float:
			avg, n = rated.get(b["slug"], (0.0, 0))
			return (avg * n + mean * RATING_PULL) / (n + RATING_PULL) if n else -1.0

		out.sort(key=pulled, reverse=True)
	elif sort == "title":
		out.sort(key=lambda b: _fold(b["title"]))
	elif sort == "newest":
		out.sort(key=lambda b: (b.get("year") is None, -(b.get("year") or 0)))
	elif sort == "oldest":
		out.sort(key=lambda b: (b.get("year") is None, b.get("year") or 0))
	elif sort in ("cheapest", "dearest"):
		out.sort(key=lambda b: prices.price_of(b, usual), reverse=sort == "dearest")
	return out


def books(reader: dict | None, country: str | None, f: Filters, sort: Sort, offset: int, limit: int) -> dict:
	"""A page of the books that fit `f`, how many there are, and what each filter could be set to. A
	filter's counts leave that filter itself out: they say what picking another of its choices would show."""
	usual = prices.book_price()
	rated = _ratings()
	mine = {i["book"] for i in reader["my_list"]} if reader else set()
	q = " ".join(_fold(f.q[:100]).split())
	typed = q.split()
	index = _words() if typed else {}

	kept: list[dict] = []
	fit: dict[str, int] = {}
	per_genre: dict[str, int] = {}
	per_language: dict[str, int] = {}
	per_price: dict[Range | None, int] = {}
	per_year: dict[Range | None, int] = {}
	per_rating: dict[int, int] = {}
	for b in queries._books():
		slug, price = b["slug"], prices.price_of(b, usual)
		if price is None or not available(b, country) or (f.not_mine and slug in mine):
			continue
		if typed:
			fit[slug] = _match(index[slug], q, typed)
			if not fit[slug]:
				continue
		genres = {_GENRE_SLUGS[g] for g in b.get("genres", []) if g in _GENRE_SLUGS}
		language = b.get("language") or "en"
		year = b.get("year")
		average = rated.get(slug, (0.0, 0))[0]
		misses = {
			name for name, fits in (
				("genre", not f.genres or bool(genres & f.genres)),
				("language", not f.languages or language in f.languages),
				("price", _within(price, f.price)),
				("year", _within(year, f.year)),
				("rating", average >= f.rating),
			) if not fits
		}
		if not misses:
			kept.append(b)
		if misses <= {"genre"}:
			for g in genres:
				per_genre[g] = per_genre.get(g, 0) + 1
		if misses <= {"language"}:
			per_language[language] = per_language.get(language, 0) + 1
		if misses <= {"price"}:
			band = _band(price, PRICE_BANDS)
			per_price[band] = per_price.get(band, 0) + 1
		if misses <= {"year"}:
			band = _band(year, YEAR_BANDS)
			per_year[band] = per_year.get(band, 0) + 1
		if misses <= {"rating"}:
			for least in RATINGS_FROM:
				if average >= least:
					per_rating[least] = per_rating.get(least, 0) + 1

	page = _sorted(kept, sort, usual, fit, rated)[offset : offset + limit]
	asked = sharing.asked(reader["sub"], [b["slug"] for b in page]) if reader else set()
	return {
		"total": len(kept),
		"currency": prices.CURRENCY,
		"books": [
			{
				**queries.card(b),
				"price": prices.price_of(b, usual),
				"rating": rated[b["slug"]][0] if b["slug"] in rated else None,
				"ratings": rated.get(b["slug"], (0.0, 0))[1],
				"in_library": b["slug"] in mine,
				"asked": b["slug"] in asked,
			}
			for b in page
		],
		"next_offset": offset + limit if offset + limit < len(kept) else None,
		# A choice that's picked stays, with nothing in it, so it can be taken back.
		"filters": {
			"genres": [
				{"slug": s, "name": g, "count": per_genre.get(s, 0)}
				for g, s in _GENRE_SLUGS.items() if per_genre.get(s) or s in f.genres
			],
			"languages": [
				{"code": c, "name": languages.LANGUAGES[c][0], "own_name": languages.LANGUAGES[c][1], "count": per_language.get(c, 0)}
				for c in languages.LANGUAGES if per_language.get(c) or c in f.languages
			],
			"prices": [
				{"low": r[0], "high": r[1], "count": per_price.get(r, 0)}
				for r in PRICE_BANDS if per_price.get(r) or r == f.price
			],
			"years": [
				{"low": r[0], "high": r[1], "count": per_year.get(r, 0)}
				for r in YEAR_BANDS if per_year.get(r) or r == f.year
			],
			"ratings": [
				{"low": n, "high": None, "count": per_rating.get(n, 0)}
				for n in RATINGS_FROM if per_rating.get(n) or n == f.rating
			],
		},
	}


# --- the cart ---

# free: they bought it, or added it earlier this month. month: it uses one of the month's books. pay: it
# costs its price. have: it's in their Library. gone: bookd can't give it, because it left the catalog, the
# person left the group, or it isn't for sale and none of the month's books are left for it. The first
# three are what checkout gets.
How = Literal["free", "month", "pay", "have", "gone"]
_GETS = ("free", "month", "pay")


@dataclass
class _Line:
	to: str
	book: dict
	# 0 for one that isn't for sale
	price: int
	how: How
	at: str

	@property
	def id(self) -> str:
		"""What the API calls the line: never the stored id, which holds subs."""
		return f"{member_id(self.to)}:{self.book['slug']}"


@dataclass
class _Cart:
	lines: list[_Line]
	# who the member can get books for, them first
	people: list[str]
	readers: dict[str, dict]
	effective: plans.Effective
	child: bool
	# the month's books these lines can use; None for no limit
	left: int | None

	@property
	def spare(self) -> bool:
		"""Whether the month's books cover one more book that isn't for sale."""
		return self.left is None or sum(1 for x in self.lines if x.how == "month" and not x.price) < self.left

	@property
	def total(self) -> int:
		return sum(x.price for x in self.lines if x.how == "pay")

	@property
	def version(self) -> str:
		"""Changes when what checkout would do changes. An order is for one version of a cart, made with
		one Razorpay key."""
		parts = [get_settings().razorpay_id, *sorted([x.to, x.book["slug"], x.how, x.price] for x in self.lines if x.how in _GETS)]
		return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]


def _cart(sub: str, reader: dict, country: str | None) -> _Cart:
	"""The member's cart as it stands now: what each book would take, and what's left to pay."""
	store = get_market_store()
	under = [m["sub"] for m in sharing.gets_for(sub, reader)]
	readers = {**get_reader_store().get_many_by_sub(under), sub: reader}
	e = plans.effective(reader)
	state = sharing.member_state(sub, e)
	usual = prices.book_price()
	by_slug = queries._books_by_slug()

	lines: list[_Line] = []
	for row in store.cart(sub):
		b, theirs = by_slug.get(row["book"]), readers.get(row["to"])
		if b is None:
			store.drop(sub, [(row["to"], row["book"])])
			continue
		slug, price = b["slug"], prices.price_of(b, usual)
		if theirs is None or not available(b, country):
			how: How = "gone"
		elif queries.in_library(theirs, slug):
			how = "have"
		elif slug in queries.bought(theirs) or slug in queries.adds_this_month(theirs):
			how = "free"
		else:
			how = "pay"
		lines.append(_Line(row["to"], b, price or 0, how, row["at"]))

	# Everyone they get books for draws on the same books as they do. A book that isn't for sale can't be
	# had any other way, so it goes first. Then the dearest, so what's left to pay is as little as it can be.
	left = e.left(len(queries.adds_this_month(reader))) if state["books"] == "add" else 0
	takes = sorted((x for x in lines if x.how == "pay"), key=lambda x: (x.price > 0, -x.price))
	for i, x in enumerate(takes):
		if left is None or i < left:
			x.how = "month"
		elif not x.price:
			x.how = "gone"
	return _Cart(lines, [sub, *under], readers, e, state["child"], left)


def _cart_doc(sub: str, c: _Cart) -> dict:
	names = {s: {"id": member_id(s), **person(s), "me": s == sub} for s in {*c.people, *(x.to for x in c.lines)}}
	return {
		"lines": [
			{"id": x.id, "book": queries.card(x.book), "to": names[x.to], "price": x.price, "how": x.how}
			for x in c.lines
		],
		"people": [names[s] for s in c.people],
		"total": c.total,
		"currency": prices.CURRENCY,
		"can_pay": not c.child,
		"version": c.version,
		"usage": queries.usage_for(c.readers[sub], c.effective),
	}


def cart(sub: str, reader: dict, country: str | None) -> dict:
	return _cart_doc(sub, _cart(sub, reader, country))


def _who(sub: str, reader: dict, to: str | None) -> str:
	"""The sub behind a member id the member can get books for; no id means themselves."""
	if to is None or to == member_id(sub):
		return sub
	hit = next((m["sub"] for m in sharing.gets_for(sub, reader) if member_id(m["sub"]) == to), None)
	if hit is None:
		raise MarketRefused("not_yours", "You can't get books for that person.", 403)
	return hit


def _check_new(sub: str, to: str, slug: str, reader: dict) -> None:
	theirs = reader if to == sub else get_reader_store().get_by_sub(to)
	if queries.in_library(theirs, slug):
		raise MarketRefused("have", "That book is in your Library." if to == sub else f"{person(to)['name']} has that book.")


def put(sub: str, reader: dict, country: str | None, slug: str, to: str | None) -> dict:
	"""A book into the cart, for the member or someone they get books for. Once it's there, again
	changes nothing. One that isn't for sale goes in while one of the month's books covers it: the cart is
	how whoever runs a group gets books for the others."""
	who = _who(sub, reader, to)
	state = sharing.member_state(sub)
	if state["child"] and state["books"] != "add":
		raise MarketRefused("ask", "Ask for this book instead.", 403)
	_check_new(sub, who, slug, reader)
	b = queries._books_by_slug().get(slug)
	if b and b.get("disabled"):
		# Someone who bought it still opens its page (queries.keeps).
		raise MarketRefused("not_for_sale", "That book isn't for sale anymore.")
	if b and prices.price_of(b, prices.book_price()) is None:
		now = _cart(sub, reader, country)
		if not now.spare and not any(x.to == who and x.book["slug"] == slug for x in now.lines):
			none = ", and there are no books left this month to get it with" if state["books"] == "add" else ""
			raise MarketRefused("not_for_sale", f"That book isn't for sale{none}.")
	store = get_market_store()
	if store.count(sub) >= CART_MAX:
		raise MarketRefused("cart_full", f"A cart holds {CART_MAX} books. Get these first.")
	store.put(sub, who, slug)
	return cart(sub, reader, country)


def _row(sub: str, line: str) -> dict:
	hit = next((r for r in get_market_store().cart(sub) if f"{member_id(r['to'])}:{r['book']}" == line), None)
	if hit is None:
		raise MarketRefused("not_found", "That book isn't in your cart anymore.", 404)
	return hit


def move(sub: str, reader: dict, country: str | None, line: str, to: str) -> dict:
	"""Get a book in the cart for someone else. It keeps its place."""
	row, who = _row(sub, line), _who(sub, reader, to)
	if who != row["to"]:
		_check_new(sub, who, row["book"], reader)
		store = get_market_store()
		store.put(sub, who, row["book"], row["at"])
		store.drop(sub, [(row["to"], row["book"])])
	return cart(sub, reader, country)


def remove(sub: str, reader: dict, country: str | None, line: str) -> dict:
	row = _row(sub, line)
	get_market_store().drop(sub, [(row["to"], row["book"])])
	return cart(sub, reader, country)


# --- getting what's in it ---


def _give(app: Bookd, sub: str, lines: list[dict], order: str | None = None) -> None:
	"""Put the lines' books in their Libraries and take them out of the cart. A month's book may have gone
	to someone else in the group since the cart was priced, or its reader may have left: that line stays
	in the cart. What was paid for always goes through. Safe to run twice."""
	under = {sub, *(m["sub"] for m in sharing.gets_for(sub, app.ensure(sub)))}
	done = []
	for x in lines:
		if x["how"] == "pay":
			app.buy_book(x["to"], x["book"], order or "")
		elif x["to"] not in under:
			continue
		else:
			try:
				app.add_to_list(x["to"], x["book"])
			except QuotaReached:
				continue
		sharing.settle_request(x["to"], x["book"])
		done.append((x["to"], x["book"]))
	get_market_store().drop(sub, done)


def _left(sub: str, lines: list[dict]) -> int:
	"""How many of `lines` are still in the cart, because _give couldn't give them."""
	waiting = {(r["to"], r["book"]) for r in get_market_store().cart(sub)}
	return sum(1 for x in lines if (x["to"], x["book"]) in waiting)


def checkout(app: Bookd, sub: str, reader: dict, country: str | None, version: str) -> dict:
	"""Get everything in the cart. With nothing to pay the books are in their Libraries at once; otherwise
	it answers with a Razorpay order and nothing changes until it's paid (verify, or the webhook).
	`version` is the cart the member was looking at: 409 changed when it isn't what they'd get now.
	Raises PaymentUnavailable."""
	c = _cart(sub, reader, country)
	if c.version != version:
		raise MarketRefused("changed", "Your cart changed. Look it over and try again.")
	lines = [
		{
			"book": x.book["slug"], "to": x.to, "how": x.how, "price": x.price if x.how == "pay" else 0,
			"author": earnings.terms(x.book) if x.how == "pay" else None,
		}
		for x in c.lines if x.how in _GETS
	]
	if not lines:
		raise MarketRefused("empty", "There's nothing to get in your cart.")
	if c.total == 0:
		_give(app, sub, lines)
		left = _left(sub, lines)
		return {"checkout": None, "added": len(lines) - left, "left": left, "cart": cart(sub, app.ensure(sub), country)}
	if c.child:
		raise MarketRefused("child", "Child accounts can't pay for books.", 403)
	store = get_market_store()
	# Razorpay takes one payment for an order, so two tabs, or a second try, can't pay twice for one cart.
	since = (datetime.now(timezone.utc) - timedelta(hours=ORDER_HOURS)).isoformat()
	order = store.open_order(sub, version, since)
	if order:
		pay = {"order_id": order["id"], "key_id": get_settings().razorpay_id, "amount": order["amount"], "currency": order["currency"]}
	else:
		pay = billing.order_books(sub, c.total, prices.CURRENCY)
		store.add_order(pay["order_id"], sub, lines, c.total, prices.CURRENCY, version)
	return {"checkout": {"provider": "razorpay", **pay}, "added": 0, "left": 0, "cart": _cart_doc(sub, c)}


def grant(app: Bookd, order_id: str, payment_id: str) -> dict:
	"""Give the books a paid order was for, and credit their authors. The app's proof of payment and
	Razorpay's webhook both end up here, sometimes at the same moment, and either may try again after a
	failure. So the order is marked paid last, and everything before that can run twice. Returns the order."""
	store = get_market_store()
	order = store.order(order_id)
	if order is None:
		log.error("Razorpay order %s was paid (payment %s) but isn't in bookd_orders: nobody got its books", order_id, payment_id)
		raise PaymentRejected("We couldn't find that order.")
	if order["status"] != "paid":
		sub = order["sub"]
		_give(app, sub, order["lines"], order_id)
		earnings.sold(order_id, order["lines"])
		store.paid(order_id, payment_id)
		get_payment_store().record(order_id, sub, payment_id, {
			"kind": "books", "amount": order["amount"], "currency": order["currency"],
			"books": sum(1 for x in order["lines"] if x["how"] == "pay"),
		})
	return order


def sold(slug: str) -> bool:
	"""Whether anyone has bought this book, or can still pay for an order that has it. Its author may take
	it out of the catalog, but not from them (studio, queries.keeps)."""
	since = (datetime.now(timezone.utc) - timedelta(hours=ORDER_HOURS)).isoformat()
	return get_reader_store().anyone_bought(slug) or get_market_store().being_paid(slug, since)


def verify(app: Bookd, sub: str, country: str | None, order_id: str, payment_id: str, signature: str) -> dict:
	"""What the checkout modal handed back: check it with Razorpay, then give the books. Works with the
	Marketplace switched off, since the money is spent. Raises PaymentRejected and PaymentUnavailable."""
	billing.confirm_books(sub, order_id, payment_id, signature)
	order = grant(app, order_id, payment_id)
	left = _left(sub, order["lines"])
	return {"added": len(order["lines"]) - left, "left": left, "cart": cart(sub, app.ensure(sub), country)}
