from application.forms.commands.set_form_active.request import SetFormActive
from domain.forms.interface import FormRepository


class SetFormActiveHandler:
	def __init__(self, repo: FormRepository) -> None:
		self.repo = repo

	def __call__(self, req: SetFormActive) -> None:
		form = self.repo.get(req.form_id)
		form.set_active(req.is_active)
		self.repo.save(form)
