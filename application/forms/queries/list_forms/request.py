from dataclasses import dataclass


@dataclass(frozen=True)
class ListForms:
	"""Forms across the given projects; admins see every form."""

	project_ids: list[str]
	is_admin: bool = False
	limit: int = 50
	skip: int = 0
