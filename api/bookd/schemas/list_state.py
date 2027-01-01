from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.usage import Usage


class ListState(CamelModel):
	in_my_list: bool
	# they had to ask, and the add waits for a yes (202)
	pending: bool = False
	# books added this month, after an add
	usage: Usage | None = None
