from api.trackistor.schemas.base import Camel
from api.trackistor.schemas.category_meta import CategoryMeta
from api.trackistor.schemas.site_meta import SiteMeta


class TrackistorMeta(Camel):
	sites: list[SiteMeta]
	categories: list[CategoryMeta]
