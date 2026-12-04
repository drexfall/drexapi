from pydantic import BaseModel


class ScanCreate(BaseModel):
	target_url: str
	label: str = ""
