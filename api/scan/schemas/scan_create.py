from pydantic import BaseModel, Field

from api.scan.schemas.target_url import TargetUrl


class ScanCreate(BaseModel):
	target_url: TargetUrl = Field(max_length=2048)
	label: str = ""
