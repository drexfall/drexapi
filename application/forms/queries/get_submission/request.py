from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class GetSubmission:
	form_id: UUID
	submission_id: UUID
