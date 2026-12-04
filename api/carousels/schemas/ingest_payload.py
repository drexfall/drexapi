from datetime import date

from pydantic import BaseModel

from api.carousels.schemas.ingest_carousel import IngestCarousel


class IngestPayload(BaseModel):
	source: str = "newsscraper"
	run_date: date
	carousels: list[IngestCarousel]
