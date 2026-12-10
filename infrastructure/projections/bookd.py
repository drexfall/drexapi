from eventsourcing.dispatch import singledispatchmethod
from eventsourcing.system import ProcessApplication

from domain.bookd.aggregate import Reader
from domain.bookd.tiers import FREE_TIER, tier_id
from infrastructure.persistence.bookd import get_reader_store


def _fresh(rid: str, sub: str, ts: str) -> dict:
	return {
		"id": rid, "sub": sub, "tier": FREE_TIER, "renews_at": None,
		"unlocks": {}, "my_list": [], "created_at": ts, "updated_at": ts,
		"term": None, "adult_confirmed_at": None, "profile_public": False, "author": None,
	}


class BookdReadModel(ProcessApplication):
	@singledispatchmethod
	def policy(self, domain_event, processing_event):
		"""ignore"""

	def _patch(self, e, fn) -> None:
		store = get_reader_store()
		doc = store.get(str(e.originator_id))
		if doc is None:
			return
		fn(doc)
		doc["updated_at"] = e.timestamp.isoformat()
		store.upsert(doc)

	@policy.register
	def _joined(self, e: Reader.Joined, processing_event):
		get_reader_store().upsert(_fresh(str(e.originator_id), e.sub, e.timestamp.isoformat()))

	@policy.register
	def _plan(self, e: Reader.PlanChanged, processing_event):
		def fn(doc):
			doc["tier"] = tier_id(e.tier)
			doc["renews_at"] = e.renews_at
			doc["term"] = None

		self._patch(e, fn)

	@policy.register
	def _bought(self, e: Reader.PlanBought, processing_event):
		def fn(doc):
			doc["tier"] = tier_id(e.tier)
			doc["term"] = e.term
			doc["renews_at"] = e.renews_at

		self._patch(e, fn)

	@policy.register
	def _adult(self, e: Reader.AdultConfirmed, processing_event):
		self._patch(e, lambda doc: doc.update(adult_confirmed_at=e.at))

	@policy.register
	def _visibility(self, e: Reader.ProfileVisibilityChanged, processing_event):
		self._patch(e, lambda doc: doc.update(profile_public=e.public))

	@policy.register
	def _author_on(self, e: Reader.AuthorModeEnabled, processing_event):
		def fn(doc):
			since = (doc.get("author") or {}).get("since") or e.at
			doc["author"] = {"enabled": True, "pen_name": e.pen_name, "bio": e.bio, "links": list(e.links), "since": since}

		self._patch(e, fn)

	@policy.register
	def _author_edit(self, e: Reader.AuthorProfileUpdated, processing_event):
		def fn(doc):
			doc["author"] = {**(doc.get("author") or {}), "pen_name": e.pen_name, "bio": e.bio, "links": list(e.links)}

		self._patch(e, fn)

	@policy.register
	def _author_off(self, e: Reader.AuthorModeDisabled, processing_event):
		self._patch(e, lambda doc: doc.update(author={**(doc.get("author") or {}), "enabled": False}))

	@policy.register
	def _unlocked(self, e: Reader.BookUnlocked, processing_event):
		def fn(doc):
			books = doc["unlocks"].get(e.period, [])
			if e.book not in books:
				doc["unlocks"] = {**doc["unlocks"], e.period: [*books, e.book]}

		self._patch(e, fn)

	@policy.register
	def _listed(self, e: Reader.Listed, processing_event):
		def fn(doc):
			if not any(i["book"] == e.book for i in doc["my_list"]):
				doc["my_list"] = [{"book": e.book, "added_at": e.at}, *doc["my_list"]]

		self._patch(e, fn)

	@policy.register
	def _unlisted(self, e: Reader.Unlisted, processing_event):
		def fn(doc):
			doc["my_list"] = [i for i in doc["my_list"] if i["book"] != e.book]

		self._patch(e, fn)

	@policy.register
	def _erased(self, e: Reader.Erased, processing_event):
		doc = get_reader_store().get(str(e.originator_id))
		if doc:
			get_reader_store().upsert(_fresh(doc["id"], doc["sub"], doc["created_at"]) | {"updated_at": e.timestamp.isoformat()})
