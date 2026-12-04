from pydantic import BaseModel

from api.carousels.schemas.slide_out import SlideOut


class CarouselDetail(BaseModel):
	id: str
	batch_id: str
	story_index: int
	headline: str
	summary: str
	category: str
	sources: list[str]
	credibility: float
	url: str
	status: str
	error: str
	ig_media_id: str
	ig_container_id: str
	published_at: str | None = None
	slides: list[SlideOut]
	created_at: str
	updated_at: str
