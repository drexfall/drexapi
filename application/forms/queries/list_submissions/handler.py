from application.forms.queries.list_submissions.request import ListSubmissions
from domain.forms.interface import SubmissionStore
from domain.forms.readmodels.submission import SubmissionDoc


class ListSubmissionsHandler:
	def __init__(self, submissions: SubmissionStore) -> None:
		self.submissions = submissions

	def __call__(self, req: ListSubmissions) -> list[SubmissionDoc]:
		return self.submissions.list_for_form(str(req.form_id), req.limit, req.skip)
