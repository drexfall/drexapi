from pydantic import BaseModel, Field

from api.scan.schemas.target_url import TargetUrl


class ScanPatch(BaseModel):
	label: str | None = None
	target_url: TargetUrl | None = Field(default=None, max_length=2048)
	is_active: bool | None = None
