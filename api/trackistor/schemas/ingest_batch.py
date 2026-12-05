from pydantic import Field

from api.trackistor.schemas.base import Camel
from api.trackistor.schemas.ingest_listing import IngestListing
from api.trackistor.schemas.ingest_price_point import IngestPricePoint
from api.trackistor.schemas.ingest_product import IngestProduct
from api.trackistor.schemas.tombstone import Tombstone


class IngestBatch(Camel):
	products: list[IngestProduct] = Field(default=[], max_length=2000)
	listings: list[IngestListing] = Field(default=[], max_length=2000)
	price_points: list[IngestPricePoint] = Field(default=[], max_length=5000)
	tombstones: list[Tombstone] = Field(default=[], max_length=2000)
