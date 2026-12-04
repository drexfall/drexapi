from domain.bookd.tiers import LockReason

from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.narration_track import NarrationTrack


class Narration(CamelModel):
	locked: LockReason | None
	tracks: list[NarrationTrack]
