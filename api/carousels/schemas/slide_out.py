from pydantic import BaseModel


class SlideOut(BaseModel):
	order: int
	slide_type: str
	payload: dict
	image_url: str
