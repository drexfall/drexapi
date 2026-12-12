from domain.bookd.tiers import LockReason

from api.bookd.schemas.base import CamelModel


class NarrationTrack(CamelModel):
	idx: int
	title: str
	# signed for a few hours; null while the track is locked
	url: str | None
	duration_sec: int | None
	# track n opens when chapter n does; why it doesn't, else null
	locked: LockReason | None = None
