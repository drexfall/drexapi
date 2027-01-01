"""What authors earn: their own page under /bookd/studio/earnings, and /bookd/admin/earnings, where admins
see who is owed what and write down what they've paid. Shares studio.py's rules on who an author is."""

from fastapi import APIRouter, Depends, Query

from api.bookd.admin import require_admin
from api.bookd.router import PREFIX, BookdError
from api.bookd.schemas import ApiError
from api.bookd.schemas import earnings as e
from api.bookd.studio import _STUDIO, _error, _writes, author
from api.deps import Principal
from application.bookd import admin_log, earnings, prices

_ERR = {"model": ApiError}

router = APIRouter(prefix=f"{PREFIX}/studio", tags=["bookd studio"])


@router.get("/earnings", response_model=e.StudioEarnings)
def overview(p: Principal = Depends(author)):
	"""What the author has earned and is owed, whether their books can earn yet, and how each one does."""
	return earnings.overview(p.sub)


@router.get("/earnings/statement", response_model=e.Statement)
def statement(
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=20, ge=1, le=100),
	p: Principal = Depends(author),
):
	"""Every sale, each book's views by the month, and every payment, newest first."""
	return earnings.statement(p.sub, offset, limit)


@router.put("/manuscripts/{mid}/earning", response_model=e.StudioEarnings, responses={400: _ERR, 404: _ERR, 409: _ERR})
def choose(mid: str, body: e.EarningIn, p: Principal = Depends(author)):
	"""How a published book earns: at a price its author sets, by the view, or not at all. 409 not_eligible
	until the author meets the criteria; not_live, too_short, market_off and earnings_off say what else is
	in the way. Answers with the whole page's figures."""
	_writes(p)
	try:
		return earnings.choose(p.sub, mid, body.how, body.price)
	except _STUDIO as exc:
		raise _error(exc)


admin_router = APIRouter(prefix=f"{PREFIX}/admin/earnings", tags=["bookd admin"], dependencies=[Depends(require_admin)])


def _no_member() -> BookdError:
	return BookdError(404, "not_found", "No member has that id.")


@admin_router.get("", response_model=e.AdminAuthors)
def authors(
	due: bool = Query(default=False, description="Only authors owed enough to be paid"),
	offset: int = Query(default=0, ge=0),
	limit: int = Query(default=50, ge=1, le=200),
):
	"""Authors who have earned something, the most owed first."""
	return earnings.authors(due, offset, limit)


@admin_router.get("/{rid}", response_model=e.AdminAuthorDetail, responses={404: _ERR})
def one(rid: str):
	"""One author: what they're owed, and what each of their books earned."""
	out = earnings.author(rid)
	if out is None:
		raise _no_member()
	return out


@admin_router.get("/{rid}/statement", response_model=e.Statement, responses={404: _ERR})
def author_statement(rid: str, offset: int = Query(default=0, ge=0), limit: int = Query(default=20, ge=1, le=100)):
	"""The author's statement, with which admin wrote each payment down."""
	out = earnings.author_statement(rid, offset, limit)
	if out is None:
		raise _no_member()
	return out


@admin_router.post("/{rid}/entries", response_model=e.AdminAuthorDetail, responses={400: _ERR, 404: _ERR})
def record(rid: str, body: e.EarningEntryIn, p: Principal = Depends(require_admin)):
	"""Write down a payment made to the author outside bookd (400 for more than they're owed), or put their
	balance right. It can't be changed afterwards: another entry puts a mistake right."""
	try:
		out = earnings.record(rid, body.kind, body.amount, body.note, body.key, p.sub)
	except earnings.EarningsInvalid as exc:
		raise BookdError(400, "invalid_body", str(exc))
	if out is None:
		raise _no_member()
	doc, wrote = out
	if wrote:
		action = "author_paid" if body.kind == "payout" else "earnings_corrected"
		admin_log.record(p.sub, action, "author", rid, doc["name"] or doc["username"] or "", detail=f"{prices.show(body.amount)}, {body.note}")
	return doc
