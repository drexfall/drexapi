from typing import Literal

from api.bookd.schemas.base import CamelModel

TitleFont = Literal["montserrat", "comfortaa", "poppins", "playfair", "garamond", "lora", "times", "courier"]
TextFont = Literal["serif", "garamond", "lora", "times", "comfortaa", "poppins", "courier"]
Ink = Literal["plain", "black", "grey", "brown", "red", "green", "teal", "blue", "purple"]
Highlight = Literal["yellow", "orange", "pink", "purple", "blue", "teal", "green", "grey"]


class Look(CamelModel):
	"""The fonts and text colour an author chose (domain.bookd.look), both sent and received. Null, or
	a field left out: bookd's own for a book, the book's for a chapter."""
	title_font: TitleFont | None = None
	text_font: TextFont | None = None
	ink: Ink | None = None
