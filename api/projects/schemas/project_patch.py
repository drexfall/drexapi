from pydantic import BaseModel, Field


class ProjectPatch(BaseModel):
	name: str | None = Field(default=None, max_length=120)
	description: str | None = None
	metadata: dict | None = None
