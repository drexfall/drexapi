from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class UpdateForm:
	"""None leaves a field as it is. A new schema bumps the form's version."""

	form_id: UUID
	name: str | None = None
	description: str | None = None
	schema: list | None = None
	is_public: bool | None = None
	notify_emails: list[str] | None = None
