from application.forms.queries.get_submission.request import GetSubmission
from domain.forms.interface import SubmissionStore
from domain.forms.readmodels.submission import SubmissionDoc


class GetSubmissionHandler:
	def __init__(self, submissions: SubmissionStore) -> None:
		self.submissions = submissions

	def __call__(self, req: GetSubmission) -> SubmissionDoc | None:
		# only meant for the submission just made: it is the newest one
		latest = self.submissions.list_for_form(str(req.form_id), 1, 0)
		return next((s for s in latest if s["id"] == str(req.submission_id)), None)
