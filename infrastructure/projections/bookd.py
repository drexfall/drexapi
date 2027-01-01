from eventsourcing.dispatch import singledispatchmethod
from eventsourcing.system import ProcessApplication

from domain.bookd.aggregate import Reader
from domain.bookd.tiers import FREE_TIER, TIERS, legacy_plan, v2_plan
from infrastructure.persistence.bookd import get_reader_store


def _fresh(rid: str, sub: str, ts: str) -> dict:
	# A new doc is written by this build, so its tier is a v2 id (plan_v 2). Docs from before plans v2
	# have no plan_v and read through tiers.plan_of.
	return {
		"id": rid, "sub": sub, "tier": FREE_TIER, "family": False, "duo": False, "plan_v": 2, "renews_at": None,
		"unlocks": {}, "adds": {}, "my_list": [], "bought": [], "created_at": ts, "updated_at": ts,
		"term": None, "adult_confirmed_at": None, "profile_public": False, "author": None,
		"deactivated_at": None, "share_reading": None,
		"subscription_id": None, "subscription_created_at": None, "auto_renew": False,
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

	def _set_plan(self, e, tier: str, term: str | None, renews_at: str | None) -> None:
		# tier, family, duo and plan_v go together: a doc with a v2 tier and no plan_v would read as v1.
		# Only plan handlers write plan_v. family and duo follow from the tier.
		group = TIERS[tier].group  # type: ignore[index]
		self._patch(e, lambda doc: doc.update(tier=tier, family=group, duo=tier == "duo", plan_v=2, term=term, renews_at=renews_at))

	@policy.register
	def _joined(self, e: Reader.Joined, processing_event):
		get_reader_store().upsert(_fresh(str(e.originator_id), e.sub, e.timestamp.isoformat()))

	@policy.register
	def _plan(self, e: Reader.PlanChanged, processing_event):
		self._set_plan(e, legacy_plan(e.tier), None, e.renews_at)

	@policy.register
	def _bought(self, e: Reader.PlanBought, processing_event):
		self._set_plan(e, legacy_plan(e.tier), e.term, e.renews_at)

	@policy.register
	def _plan_set(self, e: Reader.PlanSet, processing_event):
		tier = v2_plan(e.tier, bool(getattr(e, "family", False)), bool(getattr(e, "duo", False)))
		self._set_plan(e, tier, getattr(e, "term", "monthly"), e.renews_at)

	@policy.register
	def _subscription(self, e: Reader.SubscriptionSet, processing_event):
		self._patch(e, lambda doc: doc.update(
			subscription_id=e.subscription_id, subscription_created_at=e.created_at, auto_renew=e.auto_renew,
		))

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
	def _share_reading(self, e: Reader.ReadingShareChanged, processing_event):
		self._patch(e, lambda doc: doc.update(share_reading=bool(getattr(e, "on", False))))

	@policy.register
	def _unlocked(self, e: Reader.BookUnlocked, processing_event):
		def fn(doc):
			unlocks = doc.get("unlocks") or {}
			books = unlocks.get(e.period, [])
			if e.book not in books:
				doc["unlocks"] = {**unlocks, e.period: [*books, e.book]}

		self._patch(e, fn)

	@policy.register
	def _added(self, e: Reader.BookAdded, processing_event):
		def fn(doc):
			if not any(i["book"] == e.book for i in doc["my_list"]):
				doc["my_list"] = [{"book": e.book, "added_at": e.at}, *doc["my_list"]]
			adds = doc.get("adds") or {}
			books = adds.get(e.period, [])
			if e.book not in books:
				doc["adds"] = {**adds, e.period: [*books, e.book]}

		self._patch(e, fn)

	@policy.register
	def _book_bought(self, e: Reader.BookBought, processing_event):
		def fn(doc):
			if not any(i["book"] == e.book for i in doc["my_list"]):
				doc["my_list"] = [{"book": e.book, "added_at": e.at}, *doc["my_list"]]
			bought = doc.get("bought") or []
			if e.book not in bought:
				doc["bought"] = [*bought, e.book]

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
	def _deactivated(self, e: Reader.Deactivated, processing_event):
		self._patch(e, lambda doc: doc.update(deactivated_at=e.at))

	@policy.register
	def _reactivated(self, e: Reader.Reactivated, processing_event):
		self._patch(e, lambda doc: doc.update(deactivated_at=None))

	@policy.register
	def _erased(self, e: Reader.Erased, processing_event):
		doc = get_reader_store().get(str(e.originator_id))
		if doc:
			# The month's adds stay spent, as they do on the aggregate.
			fresh = _fresh(doc["id"], doc["sub"], doc["created_at"]) | {"adds": doc.get("adds") or {}}
			get_reader_store().upsert(fresh | {"updated_at": e.timestamp.isoformat()})
