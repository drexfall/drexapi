from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class SetFormActive:
	form_id: UUID
	is_active: bool
