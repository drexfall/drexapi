"""How often one caller may use a route. Signed-in people count as themselves, everyone else by address."""

from fastapi import Depends, HTTPException, Request, status

from api.deps import Principal, optional_principal, require_principal
from infrastructure.ratelimit import RateLimited, limiter

MINUTE = 60


def client_ip(request: Request) -> str:
	"""Cloudflare's view of the client when the API sits behind it, else uvicorn's (which reads
	X-Forwarded-For with --proxy-headers)."""
	return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "") or "unknown"


def _hit(name: str, who: str, limit: int) -> None:
	try:
		limiter.hit(f"trackistor.{name}:{who}", limit, MINUTE)
	except RateLimited as exc:
		raise HTTPException(
			status.HTTP_429_TOO_MANY_REQUESTS,
			f"That's a lot of requests. Try again in {exc.retry_after} seconds.",
			headers={"Retry-After": str(exc.retry_after)},
		)


def limited(name: str, *, guest: int, member: int):
	"""A dependency that answers 429 to a caller over `guest` or `member` calls of `name` a minute."""

	def check(request: Request, principal: Principal | None = Depends(optional_principal)) -> None:
		if principal:
			_hit(name, principal.sub, member)
		else:
			_hit(name, client_ip(request), guest)

	return check


def limited_member(name: str, limit: int):
	"""The same for routes that need an account; gives the route its caller."""

	def check(principal: Principal = Depends(require_principal)) -> Principal:
		_hit(name, principal.sub, limit)
		return principal

	return check
