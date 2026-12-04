from datetime import datetime

from api.catalogue.schemas.base import Camel, ObjectIdStr
from api.catalogue.schemas.product_stats import ProductStats


class IngestProduct(Camel):
	id: str = ObjectIdStr
	slug: str
	name: str
	category: str
	brand: str | None = None
	image: str | None = None
	part_tokens: list[str] = []
	tokens: list[str] = []
	attrs: dict[str, str] = {}
	aliases: list[str] = []
	stats: ProductStats = ProductStats()
	locked: bool = False
	updated_at: datetime | None = None
