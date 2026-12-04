from uuid import UUID

from application.forms.commands.delete_project_forms.request import DeleteProjectForms
from domain.forms.interface import FormRepository, FormStore


class DeleteProjectFormsHandler:
	def __init__(self, repo: FormRepository, forms: FormStore) -> None:
		self.repo = repo
		self.forms = forms

	def __call__(self, req: DeleteProjectForms) -> None:
		for fid in self.forms.ids_for_project(req.project_id):
			form = self.repo.get(UUID(fid))
			form.delete()
			self.repo.save(form)
