import hmac

from fastapi import Depends, Header, HTTPException, status

from infrastructure.config import Settings, get_settings
from infrastructure.persistence.trackistor import TrackistorUnavailable, check_available


def trackistor_ready() -> None:
	try:
		check_available()
	except TrackistorUnavailable as exc:
		raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc))


def require_trackistor_token(
	authorization: str | None = Header(default=None),
	settings: Settings = Depends(get_settings),
) -> None:
	if not settings.trackistor_ingest_token:
		raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "ingest token not configured")
	parts = (authorization or "").split()
	if len(parts) != 2 or parts[0].lower() != "bearer":
		raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
	if not hmac.compare_digest(parts[1], settings.trackistor_ingest_token):
		raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid ingest token")
