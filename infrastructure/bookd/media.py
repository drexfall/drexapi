import hashlib
import hmac
from datetime import datetime, timezone
from urllib.parse import quote

import requests

from infrastructure.config import Settings, get_settings

R2_PREFIX = "r2:"
# Long enough for a long part with pauses; the app refetches the book when the player opens.
SIGNED_URL_SECONDS = 6 * 60 * 60


def _q(s: str) -> str:
	return quote(s, safe="-_.~")


def _hmac(key: bytes, msg: str) -> bytes:
	return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def presign_v4(
	*, method: str, host: str, path: str, access_key: str, secret_key: str,
	region: str, expires: int, now: datetime | None = None,
) -> str:
	"""A presigned S3 URL. `path` is already URI-encoded per segment."""
	now = now or datetime.now(timezone.utc)
	amz_date = now.strftime("%Y%m%dT%H%M%SZ")
	scope = f"{amz_date[:8]}/{region}/s3/aws4_request"
	params = {
		"X-Amz-Algorithm": "AWS4-HMAC-SHA256",
		"X-Amz-Credential": f"{access_key}/{scope}",
		"X-Amz-Date": amz_date,
		"X-Amz-Expires": str(expires),
		"X-Amz-SignedHeaders": "host",
	}
	query = "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted(params.items()))
	canonical = "\n".join([method, path, query, f"host:{host}\n", "host", "UNSIGNED-PAYLOAD"])
	to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
	key = _hmac(("AWS4" + secret_key).encode(), amz_date[:8])
	for part in (region, "s3", "aws4_request"):
		key = _hmac(key, part)
	signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
	return f"https://{host}{path}?{query}&X-Amz-Signature={signature}"


def r2_configured(s: Settings | None = None) -> bool:
	s = s or get_settings()
	return bool(s.r2_account_id and s.r2_access_key_id and s.r2_secret_access_key and s.r2_bucket)


def r2_url(method: str, key: str, expires: int = SIGNED_URL_SECONDS) -> str:
	s = get_settings()
	return presign_v4(
		method=method,
		host=f"{s.r2_account_id}.r2.cloudflarestorage.com",
		path="/" + _q(s.r2_bucket) + "/" + "/".join(_q(seg) for seg in key.split("/")),
		access_key=s.r2_access_key_id,
		secret_key=s.r2_secret_access_key,
		region="auto",
		expires=expires,
	)


def playable_url(stored: str) -> str | None:
	"""A URL the player can open: signs R2 keys, passes anything else through."""
	if not stored.startswith(R2_PREFIX):
		return stored
	if not r2_configured():
		return None
	return r2_url("GET", stored[len(R2_PREFIX):])


def r2_exists(key: str) -> bool:
	return requests.head(r2_url("HEAD", key, 300), timeout=30).ok


def r2_put(key: str, body: bytes, content_type: str) -> None:
	res = requests.put(r2_url("PUT", key, 900), data=body, headers={"Content-Type": content_type}, timeout=300)
	if not res.ok:
		raise RuntimeError(f"R2 PUT {key} failed: {res.status_code} {res.text[:300]}")


def r2_delete(key: str) -> None:
	res = requests.delete(r2_url("DELETE", key, 300), timeout=30)
	if not res.ok and res.status_code != 404:
		raise RuntimeError(f"R2 DELETE {key} failed: {res.status_code} {res.text[:300]}")


def imagekit_configured(s: Settings | None = None) -> bool:
	"""Uploading needs only the private key; ImageKit answers with the file's URL."""
	s = s or get_settings()
	return bool(s.imagekit_private)


def is_imagekit_url(url: str, s: Settings | None = None) -> bool:
	s = s or get_settings()
	return "imagekit.io/" in url or bool(s.imagekit_url_endpoint and url.startswith(s.imagekit_url_endpoint))


def imagekit_upload(body: bytes, file_name: str, folder: str, content_type: str = "image/jpeg") -> str:
	"""Uploads the file's bytes, replacing any file of the same name; returns the hosted URL.

	The bytes, not a URL for ImageKit to fetch: Standard Ebooks answers ImageKit's fetcher with 403.
	"""
	s = get_settings()
	res = requests.post(
		"https://upload.imagekit.io/api/v1/files/upload",
		auth=(s.imagekit_private, ""),
		files={
			"file": (file_name, body, content_type),
			"fileName": (None, file_name),
			"folder": (None, folder),
			"useUniqueFileName": (None, "false"),
			"overwriteFile": (None, "true"),
		},
		timeout=120,
	)
	if not res.ok:
		raise RuntimeError(f"ImageKit {res.status_code} {res.text[:300]}")
	return res.json()["url"]
