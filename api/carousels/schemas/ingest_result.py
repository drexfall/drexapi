from pydantic import BaseModel


class IngestResult(BaseModel):
	batch_id: str
	carousel_ids: list[str]
