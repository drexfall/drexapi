"""What bookd's authors have earned and been paid. In memory without MONGODB_URI, Mongo with it, on
bookd_social's collection layer.

  bookd_earnings    the ledger. {id, sub (the author), kind, amount (paise: + is owed to them, - was paid
                    or taken back), month ("2026-12"), at} and, by kind:
                      sale        {book, slug, title, price, share, n: 1}: one book, paid for once.
                                  id "sale|<order>|<who got it>|<slug>", so an order that's granted twice
                                  pays its author once
                      views       {book, slug, title, n}: a book's views in one month, counted as they
                                  happen. id "views|<book>|<month>"
                      payout      {note, by}: an admin paid them. `by` is the admin's sub
                      correction  {note, by}: an admin put the balance right, after a refund for example.
                                  id "entry|<author>|<the app's id for it>" for both, so one that's sent
                                  twice is written once
  bookd_view_marks  {id: "<reader>|<slug>|<day>", expires}: this reader's view of this book has counted
                    that day (UTC). `reader` is the salted hash usage events carry (bookd_ops.reader_uid),
                    and Mongo deletes the row MARK_DAYS later

`book` is the manuscript's id: a slug can go to another book after its first one is deleted. Ledger rows
stay when an account is deleted, as orders do: they record payments. Subs never leave drexapi.
"""

from datetime import datetime, timedelta, timezone
from functools import lru_cache

from infrastructure.persistence.bookd_social import ASC, DESC, _coll, _MemColl

# Mongo deletes a mark up to a minute or so late, never early, so two days outlast the day it's for.
MARK_DAYS = 2


def _mark_id(reader: str, slug: str) -> str:
	return f"{reader}|{slug}|{datetime.now(timezone.utc).date().isoformat()}"


class EarningStore:
	def __init__(self, coll=_coll) -> None:
		self._ledger = coll("bookd_earnings", [([("sub", ASC), ("at", DESC)], {})])
		self._marks = coll("bookd_view_marks", [([("expires", ASC)], {"expireAfterSeconds": 0})])

	# --- crediting an author ---

	def sale(self, sub: str, order: str, to: str, book: dict, price: int, share: int, amount: int) -> bool:
		"""False when this sale is in the ledger already. `book`: {id, slug, title}."""
		now = datetime.now(timezone.utc)
		return self._ledger.insert_new({
			"id": f"sale|{order}|{to}|{book['slug']}", "sub": sub, "kind": "sale", "amount": amount,
			"book": book["id"], "slug": book["slug"], "title": book["title"], "price": price, "share": share, "n": 1,
			"month": now.strftime("%Y-%m"), "at": now.isoformat(),
		})

	def marked(self, reader: str, slug: str) -> bool:
		"""Whether this reader's view of this book has counted today."""
		return self._marks.get(_mark_id(reader, slug)) is not None

	def mark(self, reader: str, slug: str) -> bool:
		"""Count it. False when another request got there first."""
		return self._marks.insert_new({
			"id": _mark_id(reader, slug), "expires": datetime.now(timezone.utc) + timedelta(days=MARK_DAYS),
		})

	def view(self, sub: str, book: dict, rate: int) -> None:
		"""One more view this month of a book that's paid by the view. `book`: {id, slug, title}."""
		now = datetime.now(timezone.utc)
		month = now.strftime("%Y-%m")
		self._ledger.tally(
			{
				"id": f"views|{book['id']}|{month}", "sub": sub, "kind": "views",
				"book": book["id"], "slug": book["slug"], "title": book["title"], "month": month, "at": now.isoformat(),
			},
			{"n": 1, "amount": rate},
		)

	# --- what admins write down ---

	def entered(self, sub: str, key: str) -> bool:
		return self._ledger.get(f"entry|{sub}|{key}") is not None

	def entry(self, sub: str, key: str, kind: str, amount: int, note: str, by: str) -> bool:
		"""A payout or a correction. False when this one is in the ledger already."""
		now = datetime.now(timezone.utc)
		return self._ledger.insert_new({
			"id": f"entry|{sub}|{key}", "sub": sub, "kind": kind, "amount": amount, "note": note, "by": by,
			"month": now.strftime("%Y-%m"), "at": now.isoformat(),
		})

	# --- reading it ---

	def sums(self, by: tuple[str, ...], sub: str | None = None) -> list[dict]:
		"""`amount` and `n` added up for each different set of `by`, for one author or all of them."""
		return self._ledger.sums({"sub": sub} if sub else {}, by, ("amount", "n"))

	def page(self, sub: str, offset: int, limit: int) -> tuple[list[dict], int]:
		"""An author's rows, newest first, and how many there are."""
		q = {"sub": sub}
		return self._ledger.find(q, [("at", DESC)], offset, limit), self._ledger.count(q)

	def any(self, sub: str) -> bool:
		return bool(self._ledger.find({"sub": sub}, [("at", DESC)], 0, 1))

	def title(self, sub: str, book: str) -> str:
		"""What a book was called when it last earned: for one that's been deleted since."""
		rows = self._ledger.find({"sub": sub, "book": book}, [("at", DESC)], 0, 1)
		return rows[0]["title"] if rows else ""


# --- selection ---

_override: EarningStore | None = None


def use_memory_earning_store(on: bool = True) -> None:
	"""Force a fresh in-memory store (tests). Call with False to go back to settings."""
	global _override
	_override = EarningStore(coll=lambda *_: _MemColl()) if on else None


@lru_cache
def _store() -> EarningStore:
	return EarningStore()


def get_earning_store() -> EarningStore:
	return _override or _store()
