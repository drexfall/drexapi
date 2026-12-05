from datetime import datetime

from api.trackistor.schemas.base import Camel, ObjectIdStr


class IngestPricePoint(Camel):
	id: str = ObjectIdStr
	listing: str = ObjectIdStr
	site: str
	price: float
	in_stock: bool
	at: datetime
