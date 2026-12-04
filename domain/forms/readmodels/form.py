"""Projected form definition, one doc per form."""
from typing import TypedDict

from domain.forms.records import FormField


class FormDoc(TypedDict):
	id: str
	project_id: str
	owner_id: str
	slug: str
	name: str
	description: str
	schema: list[FormField]
	version: int
	is_active: bool
	is_public: bool
	notify_emails: list[str]
	created_at: str
	updated_at: str
