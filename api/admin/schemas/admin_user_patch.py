from pydantic import BaseModel


class AdminUserPatch(BaseModel):
    display_name: str | None = None
    bio: str | None = None
    is_public: bool | None = None
    is_admin: bool | None = None
