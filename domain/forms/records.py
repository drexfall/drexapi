"""Value objects for forms."""
from typing import NotRequired, TypedDict

from domain.forms.enums import FieldType


class FormField(TypedDict):
	"""One entry of a form's schema."""

	name: str
	type: FieldType
	label: NotRequired[str]
	required: NotRequired[bool]
	# choices for select / multiselect
	options: NotRequired[list[str]]
