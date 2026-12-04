from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class SubmitForm:
	form_id: UUID
	data: dict
	submitter: str | None = None
	ip: str | None = None
	user_agent: str = ""
