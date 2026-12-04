"""Read side: projects Reader events into one bookd_readers doc per member.

Wired into a System with the Bookd app in application/bookd/service.py. Each
handler applies its event to the stored doc and is idempotent, so a
re-delivered event changes nothing.
"""
from eventsourcing.dispatch import singledispatchmethod
from eventsourcing.system import ProcessApplication

from domain.bookd.aggregate import Reader
from infrastructure.persistence.bookd import get_reader_store


def _fresh(rid: str, sub: str, ts: str) -> dict:
	return {
		"id": rid, "sub": sub, "tier": "free", "renews_at": None,
		"unlocks": {}, "my_list": [], "created_at": ts, "updated_at": ts,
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
			doc["tier"] = e.tier
			doc["renews_at"] = e.renews_at

		self._patch(e, fn)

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
