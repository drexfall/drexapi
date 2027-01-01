"""Whether the Marketplace is on and what a book costs in it; whether authors earn from their books and how
much they get. All of these are admin settings (PUT /admin/settings), and an admin can give any book bookd
brought in a price of its own (PATCH /admin/books/{slug}).

They're apart from market.py and earnings.py because sharing, queries and social read them, and those two
import all three. Amounts are in paise.
"""

import time

from infrastructure.persistence.bookd_social import get_flag_store

CURRENCY = "INR"
# What a book costs until an admin sets another price in Settings.
BOOK_PRICE = 4900
# Razorpay refuses orders under ₹1.
PRICE_MIN = 100
PRICE_MAX = 1_000_000

# What authors get until an admin says otherwise: their part of a sale (percent), what one view pays, and
# how much an author has to be owed before bookd pays it out.
AUTHOR_SHARE = 70
VIEW_RATE = 10
VIEW_RATE_MAX = 10_000
PAYOUT_MIN = 50_000

# The switches are read from the store at most this often. Flipping one here (_switch) shows at once.
_TTL = 30
_switches: dict[str, tuple[float, bool]] = {}


class PriceInvalid(ValueError):
	pass


def _on(name: str) -> bool:
	held = _switches.get(name)
	if held is None or time.monotonic() - held[0] > _TTL:
		held = _switches[name] = (time.monotonic(), bool(get_flag_store().get(name, False)))
	return held[1]


def _switch(name: str, on: bool) -> None:
	get_flag_store().set(name, bool(on))
	_switches[name] = (time.monotonic(), bool(on))


# --- the Marketplace ---


def market_enabled() -> bool:
	"""The admins' switch for the Marketplace. Off, the default: nobody sees it or its prices, nobody can
	buy a book, and a Duo or Family works as it did before it: no managers, and members add books by
	themselves. Nothing stored is lost while it's off."""
	return _on("marketplace_enabled")


def set_market(on: bool) -> None:
	_switch("marketplace_enabled", on)


def book_price() -> int:
	"""What a book without a price of its own costs."""
	return int(get_flag_store().get("book_price", BOOK_PRICE))


def price_of(b: dict, usual: int) -> int | None:
	"""What `b` costs, or None when it isn't for sale. `usual` is book_price(), read once for a list of
	books. A book by one of bookd's authors is for sale only at the price its author put on it
	(earnings.choose), so bookd never sells one without paying whoever wrote it."""
	if b.get("disabled"):
		return None
	if b.get("manuscript"):
		return int(b["price"]) if b.get("earns") == "price" and b.get("price") and earnings_on() else None
	return int(b.get("price") or usual)


def check(price: int) -> int:
	if not PRICE_MIN <= price <= PRICE_MAX:
		raise PriceInvalid(f"A price is between {show(PRICE_MIN)} and {show(PRICE_MAX)}.")
	return int(price)


def set_book_price(price: int) -> None:
	get_flag_store().set("book_price", check(price))


# --- what authors get ---


def earnings_on() -> bool:
	"""The admins' switch for paying authors. Off, the default: no author can pick how a book earns, no
	view counts, and no author's book is for sale. What authors are owed stays owed, and a sale whose
	payment was already under way still pays its author."""
	return _on("author_earnings_enabled")


def set_earnings(on: bool) -> None:
	_switch("author_earnings_enabled", on)


def author_share() -> int:
	"""The author's part of what a reader pays for their book, in percent."""
	return int(get_flag_store().get("author_share", AUTHOR_SHARE))


def check_share(percent: int) -> int:
	if not 1 <= percent <= 100:
		raise PriceInvalid("An author's share is between 1 and 100 percent.")
	return int(percent)


def set_author_share(percent: int) -> None:
	get_flag_store().set("author_share", check_share(percent))


def view_rate() -> int:
	"""What one view of a book that's paid by the view earns its author."""
	return int(get_flag_store().get("view_rate", VIEW_RATE))


def check_view_rate(rate: int) -> int:
	if not 1 <= rate <= VIEW_RATE_MAX:
		raise PriceInvalid(f"A view pays between {show(1)} and {show(VIEW_RATE_MAX)}.")
	return int(rate)


def set_view_rate(rate: int) -> None:
	get_flag_store().set("view_rate", check_view_rate(rate))


def payout_min() -> int:
	"""How much an author has to be owed before they're on the admins' list to pay."""
	return int(get_flag_store().get("payout_min", PAYOUT_MIN))


def check_payout_min(amount: int) -> int:
	if not PRICE_MIN <= amount <= PRICE_MAX:
		raise PriceInvalid(f"The smallest payout is between {show(PRICE_MIN)} and {show(PRICE_MAX)}.")
	return int(amount)


def set_payout_min(amount: int) -> None:
	get_flag_store().set("payout_min", check_payout_min(amount))


def show(price: int) -> str:
	""""₹49", "₹49.50" or "-₹49"."""
	sign, price = "-" if price < 0 else "", abs(price)
	return f"{sign}₹{price // 100:,}" if price % 100 == 0 else f"{sign}₹{price / 100:,.2f}"
