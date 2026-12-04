from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.usage import Usage
from api.bookd.schemas.user import User


class Me(CamelModel):
	user: User
	usage: Usage
