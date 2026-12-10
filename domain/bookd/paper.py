"""A book's paper: the background of its pages in the reader, chosen by its author in the studio.

	None                    plain: white pages, dark brown in dark mode. Every book starts so.
	{"kind": <preset>}      one of PRESETS, textures the apps carry (bookd's src/lib/paper.ts)
	{"kind": "image", "image": url, "image_dark": url | None, "fade": 0.3}
	                        the author's own picture, uploaded to the book. `image_dark` is shown in
	                        dark mode; without one the apps darken `image`. `fade` is how much of the
	                        page colour lies over the picture, 0 to FADE_MAX, so text stays readable.

A chapter can have paper of its own, stored on the chapter: absent to follow the book, {"kind":
"plain"} for plain pages in a book that has paper, or any of the above.

The apps draw paper only under their Light and Dark themes; Sepia and High contrast keep their
own pages, and a reader can turn a book's paper off.
"""

from collections.abc import Callable

PRESETS = ("ivory", "linen", "cold-press", "crumpled", "fibre", "dotted", "blue", "aged")
FADE_MAX = 0.9
FADE_DEFAULT = 0.3


class PaperInvalid(ValueError):
	pass


def clean_paper(value: object, uploaded: Callable[[str], bool]) -> dict | None:
	"""The paper as stored, from what the app sent. `uploaded` says whether a URL is a picture
	uploaded to this book: a book's pages never load pictures from anywhere else."""
	if value is None:
		return None
	if not isinstance(value, dict):
		raise PaperInvalid("The page background must be an object.")
	kind = value.get("kind")
	if kind in (None, "", "plain"):
		return None
	if kind in PRESETS:
		return {"kind": kind}
	if kind != "image":
		raise PaperInvalid(f"“{kind}” isn't a page background bookd has.")
	image = value.get("image")
	dark = value.get("image_dark") or None
	if not isinstance(image, str) or not uploaded(image):
		raise PaperInvalid("Upload the picture for the page background first.")
	if dark is not None and (not isinstance(dark, str) or not uploaded(dark)):
		raise PaperInvalid("Upload the dark-mode picture first.")
	fade = value.get("fade")
	if fade is None:
		fade = FADE_DEFAULT
	if not isinstance(fade, (int, float)) or isinstance(fade, bool):
		raise PaperInvalid("The fade must be a number.")
	return {"kind": "image", "image": image, "image_dark": dark, "fade": round(min(FADE_MAX, max(0.0, float(fade))), 2)}


def clean_chapter_paper(value: object, uploaded: Callable[[str], bool]) -> dict | None:
	"""A chapter's own paper as stored: None to follow the book, {"kind": "plain"} for plain pages."""
	if value is None:
		return None
	if isinstance(value, dict) and value.get("kind") == "plain":
		return {"kind": "plain"}
	return clean_paper(value, uploaded)


def images(paper: dict | None) -> list[str]:
	"""The pictures a paper shows."""
	if not paper or paper.get("kind") != "image":
		return []
	return [u for u in (paper.get("image"), paper.get("image_dark")) if u]
