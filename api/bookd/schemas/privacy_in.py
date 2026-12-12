from api.bookd.schemas.base import CamelModel


class PrivacyIn(CamelModel):
	"""PUT /me/privacy."""
	# share "is reading" snippets with followers
	share_reading: bool
