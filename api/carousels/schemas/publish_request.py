from pydantic import BaseModel


class PublishRequest(BaseModel):
	caption: str | None = None
