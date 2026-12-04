from dataclasses import dataclass


@dataclass(frozen=True)
class ListProjectForms:
	project_id: str
	limit: int = 50
	skip: int = 0
