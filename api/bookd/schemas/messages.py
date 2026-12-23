from typing import Literal

from pydantic import Field

from api.bookd.schemas.base import CamelModel

MessageKind = Literal["dmca", "request", "feedback"]


class MessageIn(CamelModel):
	"""POST /messages. Which fields are needed depends on `kind`:
	dmca: name, email, work, urls, signature, and both statements true;
	request: title (author, note optional); feedback: message (topic optional).
	Requests and feedback come from signed-in members, so they carry no name or email."""
	kind: MessageKind
	name: str = Field(default="", max_length=200)
	email: str = Field(default="", max_length=254)
	# dmca
	work: str = Field(default="", max_length=4000)
	urls: str = Field(default="", max_length=4000)
	signature: str = Field(default="", max_length=200)
	good_faith: bool = False
	accurate: bool = False
	# request
	title: str = Field(default="", max_length=300)
	author: str = Field(default="", max_length=200)
	note: str = Field(default="", max_length=2000)
	# feedback
	topic: Literal["bug", "idea", "content", "other"] = "other"
	message: str = Field(default="", max_length=5000)


class Message(CamelModel):
	id: str
	kind: MessageKind
	status: Literal["new", "done"]
	created_at: str
	# what was sent, by field name; `account` when they were signed in
	fields: dict[str, str | bool]
	account: str | None = None
	country: str | None = None


class Messages(CamelModel):
	total: int
	messages: list[Message]
	next_offset: int | None


class MessageStatusIn(CamelModel):
	status: Literal["new", "done"]
