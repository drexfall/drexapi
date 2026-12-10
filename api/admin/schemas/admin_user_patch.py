from pydantic import BaseModel, ConfigDict


class AdminUserPatch(BaseModel):
    # Roles and permissions live in Auth0, so an is_admin here is refused, not silently ignored.
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = None
    bio: str | None = None
    is_public: bool | None = None
