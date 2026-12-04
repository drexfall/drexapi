from uuid import UUID

from pydantic import BaseModel

from api.projects.schemas.role import Role


class RoleAssign(BaseModel):
    user_id: str  # Auth0 sub
    project_id: UUID
    role: Role
