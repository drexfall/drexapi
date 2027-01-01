"""The Marketplace (/bookd/market): the books with their prices, the member's cart, and paying for it.
Prices are in the currency's minor unit (paise for INR)."""

from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.book_card import BookCard
from api.bookd.schemas.library import LibraryGenre, LibraryLanguage
from api.bookd.schemas.reviewer import Reviewer
from api.bookd.schemas.usage import Usage


class MarketBook(BookCard):
	price: int
	# the mean of readers' ratings, 0-100, and how many there are; null with none
	rating: float | None
	ratings: int
	# it's in the viewer's Library
	in_library: bool = False
	# they asked for it, and whoever runs their Duo or Family hasn't answered
	asked: bool = False


class MarketBand(CamelModel):
	"""From `low`, up to but not including `high`; null for no end."""
	low: int | None
	high: int | None
	count: int


class MarketFilters(CamelModel):
	"""What each filter can be set to, with how many books that would show under the other filters."""
	genres: list[LibraryGenre]
	languages: list[LibraryLanguage]
	prices: list[MarketBand]
	years: list[MarketBand]
	# mean ratings from `low` up
	ratings: list[MarketBand]


class MarketBooks(CamelModel):
	total: int
	currency: str
	books: list[MarketBook]
	next_offset: int | None
	filters: MarketFilters


class CartPerson(Reviewer):
	# their member id, as on FamilyMember
	id: str
	me: bool


class CartLine(CamelModel):
	id: str
	book: BookCard
	# whose Library it goes to
	to: CartPerson
	price: int
	# free: they bought it before, or added it earlier this month. month: it uses one of the month's
	# books. pay: it costs `price`. have: it's in their Library. gone: bookd can't get it for them now.
	# Checkout gets the first three.
	how: Literal["free", "month", "pay", "have", "gone"]


class Cart(CamelModel):
	"""In the order the books went in."""
	lines: list[CartLine]
	# who the member can get books for, them first; anyone after that is in the Duo or Family they run
	people: list[CartPerson]
	total: int
	currency: str
	# false for a child, who can only get books that cost nothing
	can_pay: bool
	# send it with checkout, which refuses a cart that has changed since
	version: str
	usage: Usage


class CartIn(CamelModel):
	book: str = Field(max_length=120)
	# a CartPerson's id; left out, the book is for the member
	to: str | None = Field(default=None, max_length=60)


class CartLinePatch(CamelModel):
	to: str = Field(max_length=60)


class CheckoutIn(CamelModel):
	version: str = Field(max_length=64)


class BooksCheckout(CamelModel):
	"""What the app's Razorpay Checkout modal opens with."""
	provider: Literal["razorpay"]
	key_id: str
	order_id: str
	amount: int
	currency: str


class CheckoutOut(CamelModel):
	# null when there was nothing to pay: the books are in their Libraries
	checkout: BooksCheckout | None
	# books that went into Libraries, and any that couldn't and are still in the cart
	added: int
	left: int
	cart: Cart


class BooksProofIn(CamelModel):
	"""What Razorpay Checkout's handler returns for an order."""
	razorpay_order_id: str = Field(max_length=40)
	razorpay_payment_id: str = Field(max_length=40)
	razorpay_signature: str = Field(max_length=128)


class BooksPaid(CamelModel):
	added: int
	left: int
	cart: Cart
