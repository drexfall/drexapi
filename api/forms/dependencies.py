"""Builds forms handlers with their infrastructure adapters (composition root).

Plain functions rather than FastAPI dependencies: the MCP server calls the
route functions directly.
"""
from application.forms.commands.create_form.handler import CreateFormHandler
from application.forms.commands.delete_project_forms.handler import DeleteProjectFormsHandler
from application.forms.commands.set_form_active.handler import SetFormActiveHandler
from application.forms.commands.submit_form.handler import SubmitFormHandler
from application.forms.commands.update_form.handler import UpdateFormHandler
from application.forms.queries.get_form.handler import GetFormHandler
from application.forms.queries.get_submission.handler import GetSubmissionHandler
from application.forms.queries.list_forms.handler import ListFormsHandler
from application.forms.queries.list_project_forms.handler import ListProjectFormsHandler
from application.forms.queries.list_submissions.handler import ListSubmissionsHandler
from infrastructure.forms.persistence.repository import get_form_repository
from infrastructure.forms.persistence.stores import get_form_store, get_submission_store
from infrastructure.persistence.projects import get_read_store as get_project_store


def create_form() -> CreateFormHandler:
    return CreateFormHandler(get_form_repository(), get_form_store(), get_project_store())


def update_form() -> UpdateFormHandler:
    return UpdateFormHandler(get_form_repository())


def set_form_active() -> SetFormActiveHandler:
    return SetFormActiveHandler(get_form_repository())


def delete_project_forms() -> DeleteProjectFormsHandler:
    return DeleteProjectFormsHandler(get_form_repository(), get_form_store())


def submit_form() -> SubmitFormHandler:
    return SubmitFormHandler(get_form_repository(), get_form_store(), get_project_store())


def get_form() -> GetFormHandler:
    return GetFormHandler(get_form_store())


def list_forms() -> ListFormsHandler:
    return ListFormsHandler(get_form_store())


def list_project_forms() -> ListProjectFormsHandler:
    return ListProjectFormsHandler(get_form_store())


def list_submissions() -> ListSubmissionsHandler:
    return ListSubmissionsHandler(get_submission_store())


def get_submission() -> GetSubmissionHandler:
    return GetSubmissionHandler(get_submission_store())
