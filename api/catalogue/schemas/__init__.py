"""Catalogue request bodies. The catalogue speaks camelCase on the wire (the
scraper's and PartsPulse UI's field names); fields are snake_case here with
camelCase aliases, and docs are stored by alias."""
from api.catalogue.schemas.alert_create import AlertCreate
from api.catalogue.schemas.alert_patch import AlertPatch
from api.catalogue.schemas.bom_item_write import BomItemWrite
from api.catalogue.schemas.bom_write import BomWrite
from api.catalogue.schemas.catalogue_meta import CatalogueMeta
from api.catalogue.schemas.category_meta import CategoryMeta
from api.catalogue.schemas.ingest_batch import IngestBatch
from api.catalogue.schemas.ingest_listing import IngestListing
from api.catalogue.schemas.ingest_price_point import IngestPricePoint
from api.catalogue.schemas.ingest_product import IngestProduct
from api.catalogue.schemas.ingest_run import IngestRun
from api.catalogue.schemas.product_stats import ProductStats
from api.catalogue.schemas.project_stores_write import ProjectStoresWrite
from api.catalogue.schemas.site_meta import SiteMeta
from api.catalogue.schemas.site_result import SiteResult
from api.catalogue.schemas.task_ack import TaskAck
from api.catalogue.schemas.tombstone import Tombstone

__all__ = [
	"AlertCreate",
	"AlertPatch",
	"BomItemWrite",
	"BomWrite",
	"CatalogueMeta",
	"CategoryMeta",
	"IngestBatch",
	"IngestListing",
	"IngestPricePoint",
	"IngestProduct",
	"IngestRun",
	"ProductStats",
	"ProjectStoresWrite",
	"SiteMeta",
	"SiteResult",
	"TaskAck",
	"Tombstone",
]
