"""Enumerations for forms."""
from enum import StrEnum


class FieldType(StrEnum):
	TEXT = "text"
	TEXTAREA = "textarea"
	EMAIL = "email"
	NUMBER = "number"
	URL = "url"
	CHECKBOX = "checkbox"
	SELECT = "select"
	MULTISELECT = "multiselect"
	DATE = "date"
