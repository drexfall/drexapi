from api.catalogue.schemas.base import Camel


class CategoryMeta(Camel):
	slug: str
	name: str
