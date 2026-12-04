from application.forms.queries.list_forms.request import ListForms
from domain.forms.interface import FormStore
from domain.forms.readmodels.form import FormDoc


class ListFormsHandler:
	def __init__(self, forms: FormStore) -> None:
		self.forms = forms

	def __call__(self, req: ListForms) -> list[FormDoc]:
		return self.forms.list_for(req.project_ids, req.is_admin, req.limit, req.skip)
