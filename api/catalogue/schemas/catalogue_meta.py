from api.catalogue.schemas.base import Camel
from api.catalogue.schemas.category_meta import CategoryMeta
from api.catalogue.schemas.site_meta import SiteMeta


class CatalogueMeta(Camel):
	sites: list[SiteMeta]
	categories: list[CategoryMeta]
