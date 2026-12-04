from pydantic import BaseModel


class IngestSlide(BaseModel):
	type: str
	model_config = {"extra": "allow"}  # remaining fields are free-form per slide type
