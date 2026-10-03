"""Catalogue request bodies. The catalogue speaks camelCase on the wire (the
scraper's and PartsPulse UI's field names); fields are snake_case here with
camelCase aliases, and docs are stored by alias."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

ObjectIdStr = Field(pattern=r"^[a-f0-9]{24}$")


class Camel(BaseModel):
	model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

	def doc(self) -> dict:
		return self.model_dump(by_alias=True, exclude_none=True)


# --- ingest (scraper -> drexapi) ---


class ProductStats(Camel):
	best_price: float | None = None
	best_site: str | None = None
	max_price: float | None = None
	in_stock_count: int = 0
	listing_count: int = 0
	site_count: int = 0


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


class IngestListing(Camel):
	id: str = ObjectIdStr
	product: str = ObjectIdStr
	site: str
	external_id: str
	url: str
	title: str
	sku: str | None = None
	image: str | None = None
	brand: str | None = None
	price: float
	mrp: float | None = None
	in_stock: bool
	category: str | None = None
	# parsed store description: {sections, specs, docs}
	info: dict | None = None
	# how detailed `info` is; the product page shows the richest description
	info_score: int = 0
	match_score: float | None = None
	match_method: Literal["auto", "new", "manual"] = "auto"
	last_seen_at: datetime
	updated_at: datetime | None = None


class IngestPricePoint(Camel):
	id: str = ObjectIdStr
	listing: str = ObjectIdStr
	site: str
	price: float
	in_stock: bool
	at: datetime


class Tombstone(Camel):
	"""A product the scraper deleted. `into` is where its listings went, when known (merge, rematch)."""
	product_id: str = ObjectIdStr
	into: str | None = Field(default=None, pattern=r"^[a-f0-9]{24}$")
	at: datetime


class IngestBatch(Camel):
	products: list[IngestProduct] = Field(default=[], max_length=2000)
	listings: list[IngestListing] = Field(default=[], max_length=2000)
	price_points: list[IngestPricePoint] = Field(default=[], max_length=5000)
	tombstones: list[Tombstone] = Field(default=[], max_length=2000)


class SiteResult(Camel):
	site: str
	ok: bool
	listings_seen: int = 0
	listings_created: int = 0
	price_changes: int = 0
	details_fetched: int = 0
	requests: int = 0
	errors: list[str] = []
	duration_ms: int = 0


class SiteMeta(Camel):
	key: str
	name: str
	base_url: str
	platform: str
	strategy: str
	band: str
	enabled: bool


class CategoryMeta(Camel):
	slug: str
	name: str


class CatalogueMeta(Camel):
	sites: list[SiteMeta]
	categories: list[CategoryMeta]


class IngestRun(Camel):
	id: str = ObjectIdStr
	trigger: Literal["schedule", "manual", "cli"]
	status: Literal["running", "done", "failed"]
	started_at: datetime
	finished_at: datetime | None = None
	sites: list[SiteResult] = []
	error: str | None = None
	# when the scraper expects to sync next (it runs on someone's machine)
	next_run_at: datetime | None = None
	meta: CatalogueMeta | None = None


class TaskAck(Camel):
	ids: list[str] = Field(max_length=500)


# --- project-scoped (UI -> drexapi) ---


class BomItemWrite(Camel):
	id: str | None = None
	product: str = ObjectIdStr
	qty: int = Field(ge=1, le=100_000)
	note: str | None = Field(default=None, max_length=200)


class BomWrite(Camel):
	name: str = Field(min_length=1, max_length=120)
	description: str = Field(default="", max_length=1000)
	items: list[BomItemWrite] = Field(default=[], max_length=500)


class AlertCreate(Camel):
	product: str = ObjectIdStr
	type: Literal["price_below", "price_drop", "back_in_stock"]
	threshold: float | None = Field(default=None, gt=0)
	site: str | None = None

	@model_validator(mode="after")
	def _threshold(self):
		if self.type != "back_in_stock" and self.threshold is None:
			raise ValueError("Set a price or percentage")
		if self.type == "price_drop" and self.threshold >= 100:
			raise ValueError("Percentage must be under 100")
		return self


class AlertPatch(Camel):
	active: bool | None = None
	threshold: float | None = Field(default=None, gt=0)


class ProjectStoresWrite(Camel):
	# None: every store
	sites: list[str] | None
