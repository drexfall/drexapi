from uuid import UUID

from application.forms.commands.submit_form.request import SubmitForm
from domain.forms.aggregate import FormSubmission
from domain.forms.interface import FormNotFound, FormRepository, FormStore
from domain.forms.validation import validate_submission
from domain.projects.readmodels.store import ReadModelStore as ProjectStore


class SubmitFormHandler:
	def __init__(self, repo: FormRepository, forms: FormStore, projects: ProjectStore) -> None:
		self.repo = repo
		self.forms = forms
		self.projects = projects

	def __call__(self, req: SubmitForm) -> UUID:
		doc = self.forms.get(str(req.form_id))
		# legacy forms may predate the project requirement or outlive their project
		if not doc or not doc["is_active"] or not doc["project_id"] or self.projects.get(doc["project_id"]) is None:
			raise FormNotFound(str(req.form_id))
		clean = validate_submission(doc["schema"], req.data)
		submission = FormSubmission(
			form_id=str(req.form_id), form_version=doc["version"], submitter=req.submitter,
			data=clean, ip=req.ip, user_agent=req.user_agent[:512],
		)
		self.repo.save(submission)
		return submission.id
