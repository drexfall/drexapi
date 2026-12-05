from pydantic import EmailStr, Field

from api.bookd.schemas.base import CamelModel


class NewsletterIn(CamelModel):
	email: EmailStr
	# where the form was, e.g. "footer"
	source: str = Field(default="footer", max_length=40)
