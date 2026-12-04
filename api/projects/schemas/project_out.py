from uuid import UUID

from pydantic import BaseModel

from domain.projects.aggregate import Project


class ProjectOut(BaseModel):
	id: UUID
	slug: str
	name: str
	description: str
	owner_id: str
	status: str
	metadata: dict

	@classmethod
	def from_aggregate(cls, p: Project) -> "ProjectOut":
		return cls(
			id=p.id,
			slug=p.slug,
			name=p.name,
			description=p.description,
			owner_id=p.owner_id,
			status=p.status,
			metadata=p.metadata,
		)
