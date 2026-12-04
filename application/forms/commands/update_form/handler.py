from application.forms.commands.update_form.request import UpdateForm
from domain.forms.interface import FormRepository
from domain.forms.validation import validate_schema


class UpdateFormHandler:
	def __init__(self, repo: FormRepository) -> None:
		self.repo = repo

	def __call__(self, req: UpdateForm) -> None:
		form = self.repo.get(req.form_id)
		schema = validate_schema(req.schema) if req.schema is not None else form.schema
		changes = {
			"name": req.name, "description": req.description,
			"is_public": req.is_public, "notify_emails": req.notify_emails,
		}
		form.update(changes, schema)
		self.repo.save(form)
