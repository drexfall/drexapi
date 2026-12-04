from pydantic import BaseModel


class MemberItem(BaseModel):
	user_id: str
	role: str
