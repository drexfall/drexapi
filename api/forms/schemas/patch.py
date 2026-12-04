from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class FormPatch(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str | None = None
    description: str | None = None
    # non-union so the alias is unambiguous; presence detected via exclude_unset
    form_schema: Annotated[list, Field(validation_alias="schema")] = []
    is_public: bool | None = None
    notify_emails: list[str] | None = None
    is_active: bool | None = None
