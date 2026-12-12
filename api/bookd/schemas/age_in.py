from datetime import date

from api.bookd.schemas.base import CamelModel


class AgeIn(CamelModel):
	"""POST /me/age. Only the confirmation is kept, never the date."""
	birth_date: date
