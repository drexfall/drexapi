from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AfterValidator


def is_web_url(value: str) -> bool:
	parts = urlsplit(value)
	return parts.scheme in ("http", "https") and bool(parts.hostname)


def _check(value: str) -> str:
	value = value.strip()
	if not is_web_url(value):
		raise ValueError("target_url must be an http(s) URL with a host")
	return value


# QR codes redirect to this, so only plain web URLs: no javascript:, data:, etc.
TargetUrl = Annotated[str, AfterValidator(_check)]
