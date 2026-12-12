from api.bookd.schemas.base import CamelModel
from api.bookd.schemas.catalog_row import CatalogRow
from api.bookd.schemas.continue_card import ContinueCard
from api.bookd.schemas.hero import Hero


class Catalog(CamelModel):
	hero: Hero | None
	continue_reading: list[ContinueCard]
	rows: list[CatalogRow]
	# Where the next page of rows starts (GET /catalog?row_offset=); None after the last row.
	next_row_offset: int | None = None
