from application.forms.queries.get_form.request import GetForm
from domain.forms.interface import FormStore
from domain.forms.readmodels.form import FormDoc


class GetFormHandler:
	def __init__(self, forms: FormStore) -> None:
		self.forms = forms

	def __call__(self, req: GetForm) -> FormDoc | None:
		return self.forms.get(str(req.form_id))
