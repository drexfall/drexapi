from pydantic import BaseModel, Field

from api.carousels.schemas.ingest_slide import IngestSlide


class IngestCarousel(BaseModel):
	story_index: int = 0
	headline: str = Field(max_length=512)
	summary: str = ""
	category: str = "other"
	sources: list[str] = Field(default_factory=list)
	credibility: float = 0.0
	url: str = ""
	slides: list[IngestSlide]
