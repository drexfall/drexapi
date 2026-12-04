from pydantic import BaseModel


class RoleAssign(BaseModel):
    user_id: str  # Auth0 sub
    project_id: str
    role: str
