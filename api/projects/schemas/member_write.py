from pydantic import BaseModel

from api.projects.schemas.role import Role


class MemberWrite(BaseModel):
	user_id: str  # Auth0 sub
	role: Role
