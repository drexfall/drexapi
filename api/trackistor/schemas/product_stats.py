from api.trackistor.schemas.base import Camel


class ProductStats(Camel):
	best_price: float | None = None
	best_site: str | None = None
	max_price: float | None = None
	in_stock_count: int = 0
	listing_count: int = 0
	site_count: int = 0
