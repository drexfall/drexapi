from uuid import UUID

from application.forms.commands.create_form.request import CreateForm
from application.projects.service import CommandError, ProjectNotFound
from domain.forms.aggregate import Form, slugify
from domain.forms.interface import FormRepository, FormStore
from domain.forms.validation import validate_schema
from domain.projects.readmodels.store import ReadModelStore as ProjectStore


class CreateFormHandler:
	def __init__(self, repo: FormRepository, forms: FormStore, projects: ProjectStore) -> None:
		self.repo = repo
		self.forms = forms
		self.projects = projects

	def __call__(self, req: CreateForm) -> UUID:
		if not req.project_id or self.projects.get(req.project_id) is None:
			raise ProjectNotFound(req.project_id)
		schema = validate_schema(req.schema)
		slug = slugify(req.slug or req.name)
		if self.forms.slug_taken(req.project_id, slug):
			raise CommandError(f"slug already used in this project: {slug}")
		form = Form(
			owner_id=req.owner_id, project_id=req.project_id, slug=slug, name=req.name,
			description=req.description, schema=schema, is_public=req.is_public,
			notify_emails=list(req.notify_emails),
		)
		self.repo.save(form)
		return form.id
