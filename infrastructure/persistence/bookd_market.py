"""The Marketplace's carts and orders. In memory without MONGODB_URI, Mongo with it, on bookd_social's
collection layer.

  bookd_carts   {id: "<sub>|<to>|<book>", sub, to, book, at}: one book in one member's cart. `to` is
                who gets it: the member, or someone in their Duo or Family
  bookd_orders  {id: Razorpay's order id, sub, lines: [{book, to, how (free / month / pay), price, author
                 (whom a paid line pays and their share, earnings.terms, or null)}], amount, currency, cart (which cart it was made for), status (open / paid),
                 created_at, payment_id, paid_at}

What an order grants is kept here, not in the order's notes at Razorpay, and never changes once it's
made: a payment is for what the member saw. Subs never leave drexapi.
"""

from datetime import datetime, timezone
from functools import lru_cache

from infrastructure.persistence.bookd_social import ASC, DESC, _coll, _MemColl


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


class MarketStore:
	def __init__(self, coll=_coll) -> None:
		self._carts = coll("bookd_carts", [
			([("sub", ASC), ("at", ASC)], {}),
			([("to", ASC)], {}),
		])
		self._orders = coll("bookd_orders", [([("sub", ASC), ("created_at", DESC)], {})])

	# --- carts ---

	@staticmethod
	def _id(sub: str, to: str, book: str) -> str:
		return f"{sub}|{to}|{book}"

	def cart(self, sub: str) -> list[dict]:
		"""In the order the books went in."""
		return self._carts.find({"sub": sub}, [("at", ASC)])

	def count(self, sub: str) -> int:
		return self._carts.count({"sub": sub})

	def put(self, sub: str, to: str, book: str, at: str | None = None) -> bool:
		"""False when that book is in the cart for them already. `at` keeps a line's place when it
		moves to someone else."""
		return self._carts.insert_new({
			"id": self._id(sub, to, book), "sub": sub, "to": to, "book": book, "at": at or _now(),
		})

	def drop(self, sub: str, lines: list[tuple[str, str]]) -> None:
		"""Take (to, book) lines out of the member's cart."""
		if lines:
			self._carts.delete_many({"id": {"$in": [self._id(sub, to, book) for to, book in lines]}})

	def delete_carts(self, sub: str) -> None:
		"""Their cart, and what others were getting for them. Orders stay: they record payments."""
		self._carts.delete_many({"sub": sub})
		self._carts.delete_many({"to": sub})

	# --- orders ---

	def add_order(self, oid: str, sub: str, lines: list[dict], amount: int, currency: str, cart: str) -> None:
		self._orders.insert({
			"id": oid, "sub": sub, "lines": lines, "amount": amount, "currency": currency, "cart": cart,
			"status": "open", "created_at": _now(), "payment_id": None, "paid_at": None,
		})

	def open_order(self, sub: str, cart: str, since: str) -> dict | None:
		"""The unpaid order made for this same cart since `since`, if there is one."""
		rows = self._orders.find(
			{"sub": sub, "cart": cart, "status": "open", "created_at": {"$gte": since}}, [("created_at", DESC)], 0, 1,
		)
		return rows[0] if rows else None

	def being_paid(self, book: str, since: str) -> bool:
		"""Whether an unpaid order made since `since` has this book in it, to pay for."""
		rows = self._orders.find({"status": "open", "created_at": {"$gte": since}}, [("created_at", DESC)], 0, 10_000)
		return any(x["book"] == book and x["how"] == "pay" for r in rows for x in r["lines"])

	def order(self, oid: str) -> dict | None:
		return self._orders.get(oid)

	def paid(self, oid: str, payment_id: str) -> None:
		self._orders.update_one({"id": oid}, {"status": "paid", "payment_id": payment_id, "paid_at": _now()})


# --- selection ---

_override: MarketStore | None = None


def use_memory_market_store(on: bool = True) -> None:
	"""Force a fresh in-memory store (tests). Call with False to go back to settings."""
	global _override
	_override = MarketStore(coll=lambda *_: _MemColl()) if on else None


@lru_cache
def _store() -> MarketStore:
	return MarketStore()


def get_market_store() -> MarketStore:
	return _override or _store()
