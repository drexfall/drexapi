from pydantic import BaseModel

from api.projects.schemas.member_item import MemberItem


class ProjectListItem(BaseModel):
	"""Shape of a read-model doc (projection output)."""

	id: str
	slug: str
	name: str
	description: str
	owner_id: str
	status: str
	metadata: dict
	members: list[MemberItem] = []
	created_at: str
	updated_at: str
