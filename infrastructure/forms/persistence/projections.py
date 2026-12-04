"""Read side — projects Form / FormSubmission events into the form and submission stores.

A ProcessApplication follower of the Forms event store (see repository.py).
"""
from eventsourcing.dispatch import singledispatchmethod
from eventsourcing.system import ProcessApplication

from domain.forms.aggregate import Form, FormSubmission
from domain.forms.readmodels.form import FormDoc
from infrastructure.forms.persistence.stores import get_form_store, get_submission_store


def _form_doc(e: Form.Created) -> FormDoc:
	ts = e.timestamp.isoformat()
	return {
		"id": str(e.originator_id), "project_id": e.project_id, "owner_id": e.owner_id,
		"slug": e.slug, "name": e.name, "description": e.description, "schema": e.schema,
		"version": 1, "is_active": True, "is_public": e.is_public,
		"notify_emails": e.notify_emails, "created_at": ts, "updated_at": ts,
	}


# class name is the event store's tracking-table name; keep it
class FormReadModel(ProcessApplication):
	@singledispatchmethod
	def policy(self, domain_event, processing_event):
		"""ignore"""

	@policy.register
	def _created(self, domain_event: Form.Created, processing_event):
		get_form_store().upsert(_form_doc(domain_event))

	@policy.register
	def _updated(self, domain_event: Form.Updated, processing_event):
		fields = {
			k: v for k, v in domain_event.changes.items()
			if v is not None and k in ("name", "description", "is_public", "notify_emails")
		}
		fields["schema"] = domain_event.schema
		fields["updated_at"] = domain_event.timestamp.isoformat()
		# version bump mirrors aggregate (+1 per Updated)
		store = get_form_store()
		doc = store.get(str(domain_event.originator_id))
		if doc:
			fields["version"] = doc["version"] + 1
		store.patch(str(domain_event.originator_id), fields)

	@policy.register
	def _active(self, domain_event: Form.ActiveSet, processing_event):
		get_form_store().patch(
			str(domain_event.originator_id),
			{"is_active": domain_event.is_active, "updated_at": domain_event.timestamp.isoformat()},
		)

	@policy.register
	def _deleted(self, domain_event: Form.Deleted, processing_event):
		get_form_store().delete(str(domain_event.originator_id))

	@policy.register
	def _submitted(self, domain_event: FormSubmission.Submitted, processing_event):
		get_submission_store().append(
			{
				"id": str(domain_event.originator_id),
				"form": domain_event.form_id,
				"form_version": domain_event.form_version,
				"submitter": domain_event.submitter,
				"data": domain_event.data,
				"created_at": domain_event.timestamp.isoformat(),
			}
		)
