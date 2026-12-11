import re
import secrets

from eventsourcing.domain import Aggregate, event


_NOT_SLUG = re.compile(r"[^a-z0-9_]+")


def clean_username(raw: str) -> str | None:
	"""A chosen username in URL-safe form (lowercase letters, digits, _ and -), or None when
	nothing usable is left. An email address is refused: usernames are public."""
	raw = (raw or "").strip().lower()
	if "@" in raw:
		return None
	name = _NOT_SLUG.sub("-", raw).strip("-")[:64]
	return name if len(name) >= 3 else None


def random_username() -> str:
	"""A new member's username. Usernames are public, so it says nothing about their email."""
	return f"reader-{secrets.token_hex(4)}"


class UserProfile(Aggregate):
	@event("Provisioned")
	def __init__(self, sub: str, email: str, username: str, email_verified: bool):
		self.sub = sub
		self.email = email
		self.username = username
		self.display_name = ""
		self.bio = ""
		self.avatar_url = ""
		self.links: dict = {}
		self.is_public = False
		self.is_admin = False
		self.email_verified = email_verified
		self.deleted = False

	@event("EmailUpdated")
	def update_email(self, email: str, email_verified: bool) -> None:
		self.email = email
		self.email_verified = email_verified

	@event("ProfileUpdated")
	def update_profile(self, changes: dict) -> None:
		for key in ("display_name", "bio", "avatar_url", "links", "is_public"):
			if changes.get(key) is not None:
				setattr(self, key, changes[key])

	# Legacy: admin now comes from Auth0 permissions and nothing records this any more. It stays so
	# that profiles with stored AdminSet events still load.
	@event("AdminSet")
	def set_admin(self, is_admin: bool) -> None:
		self.is_admin = is_admin

	@event("Deleted")
	def delete(self) -> None:
		self.deleted = True
