from pydantic import BaseModel


class ScanPatch(BaseModel):
	label: str | None = None
	target_url: str | None = None
	is_active: bool | None = None
