"""FastAPI auth dependencies.

require_principal / require_admin reject with 401/403; optional_principal returns
None instead, for endpoints that work anonymously but enrich behaviour when
authenticated (e.g. public form submit attributing the submitter).
"""
from fastapi import Depends, Header, HTTPException, status

from infrastructure.auth0.tokens import Auth0Error, Principal, verify_token
from infrastructure.config import Settings, get_settings

__all__ = ["Principal", "optional_principal", "require_admin", "require_principal"]


def require_principal(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> Principal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    try:
        base = verify_token(token, settings)
    except Auth0Error as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc))

    # JIT provision / refresh the UserProfile, then enrich the principal.
    from application.accounts import ProvisioningError, get_accounts_app

    try:
        doc = get_accounts_app().provision(
            sub=base.sub, email=base.email, email_verified=base.email_verified
        )
    except ProvisioningError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
    return Principal(
        sub=base.sub,
        email=base.email,
        email_verified=base.email_verified,
        raw=base.raw,
        is_admin=bool(doc.get("is_admin")),
        username=doc.get("username", ""),
    )


def require_admin(principal: "Principal" = Depends(require_principal)) -> "Principal":
    if not principal.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Platform admin required")
    return principal


def optional_principal(
	authorization: str | None = Header(default=None),
	settings: Settings = Depends(get_settings),
) -> Principal | None:
	if not authorization or not authorization.lower().startswith("bearer "):
		return None
	token = authorization.split(" ", 1)[1].strip()
	try:
		base = verify_token(token, settings)
	except Auth0Error:
		return None
	# best-effort provisioning; ignore failures for anonymous-friendly routes
	try:
		from application.accounts import get_accounts_app

		doc = get_accounts_app().provision(
			sub=base.sub, email=base.email, email_verified=base.email_verified
		)
		return Principal(
			sub=base.sub, email=base.email, email_verified=base.email_verified,
			raw=base.raw, is_admin=bool(doc.get("is_admin")), username=doc.get("username", ""),
		)
	except Exception:
		return base
