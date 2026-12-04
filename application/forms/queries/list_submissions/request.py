from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class ListSubmissions:
	form_id: UUID
	limit: int = 500
	skip: int = 0
