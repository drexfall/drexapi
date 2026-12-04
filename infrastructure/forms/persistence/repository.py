"""Event-sourced FormRepository (domain/forms/interface.py).

Command handlers call the domain, which records pending events on the
aggregate; save() stores those events and the in-process runner hands them to
FormReadModel straight away, so reads after a write are consistent.
"""
from functools import lru_cache
from uuid import UUID

from eventsourcing.application import Application
from eventsourcing.system import SingleThreadedRunner, System

from domain.forms.aggregate import Form, FormSubmission
from domain.forms.interface import FormNotFound, FormRepository
from infrastructure.config import get_settings
from infrastructure.forms.persistence.projections import FormReadModel


# class name is the event store's table name; keep it
class Forms(Application):
	"""Event store for Form and FormSubmission aggregates."""


class EventSourcedFormRepository:
	def __init__(self, app: Forms) -> None:
		self._app = app

	def get(self, form_id: UUID) -> Form:
		try:
			return self._app.repository.get(form_id)
		except Exception as exc:
			raise FormNotFound(str(form_id)) from exc

	def save(self, *aggregates: Form | FormSubmission) -> None:
		self._app.save(*aggregates)


@lru_cache
def get_runner() -> SingleThreadedRunner:
	system = System(pipes=[[Forms, FormReadModel]])
	runner = SingleThreadedRunner(system, env=get_settings().es_env())
	runner.start()
	return runner


def get_form_repository() -> FormRepository:
	return EventSourcedFormRepository(get_runner().get(Forms))
