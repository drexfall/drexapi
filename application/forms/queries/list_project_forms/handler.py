from application.forms.queries.list_project_forms.request import ListProjectForms
from domain.forms.interface import FormStore
from domain.forms.readmodels.form import FormDoc


class ListProjectFormsHandler:
	def __init__(self, forms: FormStore) -> None:
		self.forms = forms

	def __call__(self, req: ListProjectForms) -> list[FormDoc]:
		return self.forms.list_for_project(req.project_id, req.limit, req.skip)
