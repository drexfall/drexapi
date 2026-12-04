from pydantic import BaseModel, Field


class ProjectCreate(BaseModel):
	name: str = Field(max_length=120)
	description: str = ""
	metadata: dict = Field(default_factory=dict)
