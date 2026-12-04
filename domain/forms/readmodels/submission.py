"""Projected form submission, append-only."""
from typing import TypedDict


class SubmissionDoc(TypedDict):
	id: str
	form: str
	form_version: int
	submitter: str | None
	data: dict
	created_at: str
