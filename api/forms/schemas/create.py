from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class FormCreate(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str = Field(max_length=120)
    slug: str | None = None
    project_id: UUID
    description: str = ""
    form_schema: Annotated[list, Field(validation_alias="schema")] = []
    is_public: bool = False
    notify_emails: list[str] = Field(default_factory=list)
