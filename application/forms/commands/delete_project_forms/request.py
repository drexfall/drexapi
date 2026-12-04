from dataclasses import dataclass


@dataclass(frozen=True)
class DeleteProjectForms:
	"""Cascade: a project's forms go with it."""

	project_id: str
