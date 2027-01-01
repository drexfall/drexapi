"""/bookd/market: the Marketplace. Every route but verify answers 403 market_off while the admins have it
switched off (PUT /admin/settings marketplaceEnabled)."""

import re

from fastapi import APIRouter, Depends, Query, Request

from api.bookd import schemas as s
from api.bookd.router import (
	PREFIX,
	BookdError,
	_app,
	_payments_down,
	_reader,
	_split,
	maybe_member,
	member,
	open_book,
	rate_limit,
	request_country,
)
from api.bookd.schemas import market as m
from api.deps import Principal
from application.bookd import market, prices
from application.bookd.service import Bookd, PaymentRejected, PaymentUnavailable

_ERR = {"model": s.ApiError}
# "4900-9900", "-5000", "50000-"
_RANGE = re.compile(r"^(\d{0,9})-(\d{0,9})$")


def _open() -> None:
	if not prices.market_enabled():
		raise BookdError(403, "forbidden", "The Marketplace is closed for now.", "market_off")


router = APIRouter(prefix=f"{PREFIX}/market", tags=["bookd market"])


def _refused(exc: market.MarketRefused) -> BookdError:
	return BookdError(exc.status, "not_found" if exc.status == 404 else "refused", str(exc), exc.reason)


def _range(v: str | None) -> market.Range:
	hit = _RANGE.match(v or "-")
	if not hit:
		raise BookdError(400, "invalid_body", "A range looks like 100-200, 100- or -200.")
	low, high = hit.groups()
	return (int(low) if low else None, int(high) if high else None)


@router.get("/books", response_model=m.MarketBooks, responses={400: _ERR, 403: _ERR}, dependencies=[Depends(_open)])
def market_books(
	request: Request,
	q: str = Query(default="", max_length=200),
	genres: str | None = Query(default=None, max_length=600, description="Genre slugs, comma-separated: books in any of them"),
	langs: str | None = Query(default=None, max_length=200, description="Language codes, comma-separated"),
	price: str | None = Query(default=None, max_length=20, description="Paise, from-to: 5000-10000 is 5000 up to, not including, 10000"),
	year: str | None = Query(default=None, max_length=20, description="Years, from-to, as with price"),
	rating: int = Query(default=0, ge=0, le=100, description="A mean rating of at least this"),
	not_mine: bool = Query(default=False, alias="notMine", description="Leave out what's in your Library"),
	sort: market.Sort | None = Query(default=None, description="Left out: best with a search, popular without"),
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=market.PAGE, ge=1, le=market.PAGE_MAX),
	p: Principal | None = Depends(maybe_member),
	app: Bookd = Depends(_app),
):
	"""Every book the reader can open where they are, with its price: searched, filtered, sorted, and a
	page at a time. Open to anyone; signed in, each book also says whether it's in your Library."""
	f = market.Filters(
		q=q,
		genres=frozenset(_split(genres) or ()),
		languages=frozenset(_split(langs) or ()),
		price=_range(price),
		year=_range(year),
		rating=rating,
		not_mine=not_mine,
	)
	order: market.Sort = sort or ("best" if q.strip() else "popular")
	return market.books(_reader(p, app), request_country(request), f, order, offset, limit)


@router.get("/cart", response_model=m.Cart, responses={403: _ERR}, dependencies=[Depends(_open)])
def get_cart(request: Request, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""What's in the member's cart, what each book would take, and who they can get books for."""
	return market.cart(p.sub, app.ensure(p.sub), request_country(request))


@router.post("/cart", response_model=m.Cart, responses={403: _ERR, 404: _ERR, 409: _ERR, 429: _ERR}, dependencies=[Depends(_open)])
def put_in_cart(body: m.CartIn, request: Request, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Put a book in the cart, for yourself or for someone in the Duo or Family you run. 409 have when
	it's in their Library, cart_full at 50 books; 403 ask for a child who has to ask instead."""
	rate_limit("cart", f"sub:{p.sub}", 600, 3600)
	open_book(body.book, request, p)
	try:
		return market.put(p.sub, app.ensure(p.sub), request_country(request), body.book, body.to)
	except market.MarketRefused as exc:
		raise _refused(exc)


@router.patch("/cart/{line}", response_model=m.Cart, responses={403: _ERR, 404: _ERR, 409: _ERR}, dependencies=[Depends(_open)])
def move_line(line: str, body: m.CartLinePatch, request: Request, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Get a book in the cart for someone else."""
	rate_limit("cart", f"sub:{p.sub}", 600, 3600)
	try:
		return market.move(p.sub, app.ensure(p.sub), request_country(request), line, body.to)
	except market.MarketRefused as exc:
		raise _refused(exc)


@router.delete("/cart/{line}", response_model=m.Cart, responses={403: _ERR, 404: _ERR}, dependencies=[Depends(_open)])
def drop_line(line: str, request: Request, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	try:
		return market.remove(p.sub, app.ensure(p.sub), request_country(request), line)
	except market.MarketRefused as exc:
		raise _refused(exc)


@router.post(
	"/checkout",
	response_model=m.CheckoutOut,
	responses={403: _ERR, 409: _ERR, 429: _ERR, 500: _ERR},
	dependencies=[Depends(_open)],
)
def checkout(body: m.CheckoutIn, request: Request, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""Get what's in the cart. The month's books go first; with nothing to pay the books are in their
	Libraries when this answers. Otherwise it answers with a Razorpay order for the app's checkout modal,
	and the books arrive at /market/verify. 409 changed when the cart isn't the one you saw."""
	rate_limit("checkout", f"sub:{p.sub}", 60, 3600)
	try:
		return market.checkout(app, p.sub, app.ensure(p.sub), request_country(request), body.version)
	except market.MarketRefused as exc:
		raise _refused(exc)
	except PaymentUnavailable:
		raise _payments_down()


@router.post("/verify", response_model=m.BooksPaid, responses={400: _ERR, 500: _ERR})
def verify(body: m.BooksProofIn, request: Request, p: Principal = Depends(member), app: Bookd = Depends(_app)):
	"""What Razorpay Checkout's handler returned for a cart's order: checks the signature, then puts the
	books in their Libraries. Again for the same order changes nothing. Open while the Marketplace is
	off, for whoever was paying when it was switched off."""
	try:
		return market.verify(
			app, p.sub, request_country(request), body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature,
		)
	except PaymentRejected as exc:
		raise BookdError(400, "payment_rejected", str(exc))
	except PaymentUnavailable:
		raise _payments_down()
