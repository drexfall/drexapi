from pydantic import BaseModel


class CarouselListItem(BaseModel):
	id: str
	headline: str
	category: str
	credibility: float
	status: str
	created_at: str
	published_at: str | None = None
