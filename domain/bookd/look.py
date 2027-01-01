"""How a book looks in print: the fonts, colours and text sizes its author chose in the studio.

	None                    bookd's own: its title font, the reader's serif for paragraphs, and the
	                        reading theme's ink. Every book starts so.
	{"title_font": one of TITLE_FONTS, "text_font": one of TEXT_FONTS, "ink": one of INKS}
	                        any of the three; one left out is bookd's own

A chapter can have any of the three for itself, stored on the chapter the same way: there, one left
out follows the book, and the first of each list is bookd's own in a book that has another. Inside a
chapter, any words can have an ink, a highlight and a size of their own (`styles` in
domain.bookd.chapter_format).

The apps carry the fonts and draw each colour in one shade on light pages and another on dark ones
(bookd's src/lib/book-look.ts). Like paper, colours show only under their Light and Dark themes, and a
reader can turn a book's off. A typeface the reader picked wins over the book's for paragraphs.
"""

TITLE_FONTS = ("montserrat", "comfortaa", "poppins", "playfair", "garamond", "lora", "times", "courier")
TEXT_FONTS = ("serif", "garamond", "lora", "times", "comfortaa", "poppins", "courier")
# Each colour's shade on light pages, the same as in the apps; for exported files.
INK_COLORS = {
	"black": "#0B0B0B",
	"grey": "#4C4C4C",
	"brown": "#7A3E12",
	"red": "#9E1B1B",
	"green": "#1F5A26",
	"teal": "#0B5560",
	"blue": "#1B4796",
	"purple": "#6B2790",
}
INKS = ("plain", *INK_COLORS)
# The colours behind text, the same way.
HIGHLIGHT_COLORS = {
	"yellow": "#FFEC80",
	"orange": "#FFD3A1",
	"pink": "#FFCADF",
	"purple": "#E2D2FF",
	"blue": "#C2E0FF",
	"teal": "#B5EDE8",
	"green": "#C8EFB5",
	"grey": "#DBD7D1",
}
# Sizes text can have, in points. A paragraph's normal text is TEXT_POINTS, as big on the page as each
# reader likes it, and other sizes are drawn in proportion.
TEXT_POINTS = 12
TEXT_SIZES = (8, 9, 10, 11, 12, 14, 16, 18, 20, 24, 28, 36, 48)

_CHOICES = {
	"title_font": (TITLE_FONTS, "a title font"),
	"text_font": (TEXT_FONTS, "a paragraph font"),
	"ink": (INKS, "a text colour"),
}


class LookInvalid(ValueError):
	pass


def clean_chapter_look(value: object) -> dict | None:
	"""A chapter's own look as stored, from what the app sent: None to follow the book in everything."""
	if value is None:
		return None
	if not isinstance(value, dict):
		raise LookInvalid("The fonts and colour must be an object.")
	out = {}
	for key, (known, what) in _CHOICES.items():
		pick = value.get(key)
		if pick in (None, ""):
			continue
		if pick not in known:
			raise LookInvalid(f"“{pick}” isn't {what} bookd has.")
		out[key] = pick
	return out or None


def clean_look(value: object) -> dict | None:
	"""A book's look as stored: bookd's own choices are left out, None when nothing else is picked."""
	look = clean_chapter_look(value) or {}
	return {k: v for k, v in look.items() if v != _CHOICES[k][0][0]} or None
