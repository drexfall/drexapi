from api.trackistor.schemas.base import Camel


class SiteMeta(Camel):
	key: str
	name: str
	base_url: str
	platform: str
	strategy: str
	band: str
	enabled: bool
