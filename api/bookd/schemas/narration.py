from domain.bookd.tiers import LockReason

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.narration_track import NarrationTrack


class Narration(CamelModel):
	# null whenever any track opens (old builds block the whole player on a lock); locks are per track
	locked: LockReason | None
	tracks: list[NarrationTrack]
