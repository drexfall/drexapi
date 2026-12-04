from dataclasses import dataclass, field


@dataclass(frozen=True)
class CreateForm:
	owner_id: str
	project_id: str
	name: str
	slug: str | None = None
	description: str = ""
	schema: list = field(default_factory=list)
	is_public: bool = False
	notify_emails: list[str] = field(default_factory=list)
