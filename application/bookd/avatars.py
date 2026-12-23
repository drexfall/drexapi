"""The member's own picture (PUT / DELETE /bookd/me/avatar). Sent as base64, cut to a centred square,
scaled to AVATAR_EDGE and saved again without its metadata. To ImageKit when it's configured;
otherwise kept with the studio's pictures in Mongo and served by GET /bookd/studio/images/<id>.
The URL goes on the drexapi profile as avatar_url, which bookd shows wherever the member appears."""

import base64
import binascii
import hashlib
import io

from PIL import Image, ImageOps, UnidentifiedImageError

from application.accounts import get_accounts_app
from application.bookd.studio import _DATA_URL, IMAGE_PIXELS_MAX, StudioInvalid, _image_type
from infrastructure.bookd.media import imagekit_configured, imagekit_upload
from infrastructure.persistence.bookd_studio import get_manuscript_store

AVATAR_BYTES_MAX = 5 * 1024 * 1024
AVATAR_EDGE = 512

_SAVE_AS = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "WEBP": ("image/webp", "webp")}


def _owner_key(sub: str) -> str:
	# The image id's first part, 32 hex characters like a manuscript id; Auth0 subs aren't hex.
	return hashlib.sha256(f"avatar:{sub}".encode()).hexdigest()[:32]


def _square(data: bytes) -> tuple[bytes, str, str]:
	Image.MAX_IMAGE_PIXELS = IMAGE_PIXELS_MAX
	try:
		with Image.open(io.BytesIO(data)) as im:
			fmt = im.format
			if fmt not in _SAVE_AS:
				raise StudioInvalid("Pictures can be JPEG, PNG or WebP images.")
			im.seek(0)
			pic = ImageOps.exif_transpose(im)
			pic.load()
	except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as exc:
		if isinstance(exc, StudioInvalid):
			raise
		raise StudioInvalid("That picture couldn't be read. Try a JPEG, PNG or WebP image.") from exc
	edge = min(AVATAR_EDGE, pic.width, pic.height)
	pic = ImageOps.fit(pic, (edge, edge), Image.Resampling.LANCZOS)
	out = io.BytesIO()
	if fmt == "JPEG":
		pic.convert("RGB").save(out, "JPEG", quality=88, optimize=True, progressive=True)
	elif fmt == "PNG":
		if pic.mode not in ("RGB", "RGBA", "L", "LA", "P"):
			pic = pic.convert("RGBA")
		pic.save(out, "PNG", optimize=True)
	else:
		pic.save(out, "WEBP", quality=88, method=4)
	content_type, ext = _SAVE_AS[fmt]
	return out.getvalue(), content_type, ext


def set_avatar(sub: str, image: str, api_root: str) -> None:
	try:
		data = base64.b64decode(_DATA_URL.sub("", image.strip()), validate=True)
	except (binascii.Error, ValueError):
		raise StudioInvalid("That picture didn't come through. Try again.")
	if len(data) > AVATAR_BYTES_MAX:
		raise StudioInvalid(f"Pictures can be up to {AVATAR_BYTES_MAX // (1024 * 1024)} MB.")
	if _image_type(data) is None:
		raise StudioInvalid("Pictures can be JPEG, PNG or WebP images.")
	data, content_type, ext = _square(data)
	key = _owner_key(sub)
	name = f"{key}-{hashlib.sha256(data).hexdigest()[:16]}.{ext}"
	if imagekit_configured():
		url = imagekit_upload(data, name, "/bookd/avatars", content_type)
	else:
		get_manuscript_store().put_avatar(name, key, content_type, data)
		url = f"{api_root.rstrip('/')}/bookd/studio/images/{name}"
	get_accounts_app().update_profile(sub, {"avatar_url": url})


def remove_avatar(sub: str) -> None:
	get_accounts_app().update_profile(sub, {"avatar_url": ""})
	if not imagekit_configured():
		get_manuscript_store().delete_avatars(_owner_key(sub))
