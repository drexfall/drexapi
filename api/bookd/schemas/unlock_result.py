from api.bookd.schemas.list_state import ListState


class UnlockResult(ListState):
	"""POST /books/{slug}/unlock: the same add as PUT /me/list/{slug}, plus the fields app builds
	from before plans v2 read after their Unlock button."""
	# every chapter opens now
	unlocked: bool
	unlocks_used: int
	unlocks_allowed: int | None
