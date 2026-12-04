from api.bookd.schemas.base import CamelModel


class ListState(CamelModel):
	in_my_list: bool
