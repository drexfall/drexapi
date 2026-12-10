"""Formatted chapter text: plain paragraphs, with each paragraph's formatting beside them.

A chapter is kept and sent as `paragraphs`, plain strings that search, read-aloud, word counts and
older apps use as they always have, and `format`: one entry per paragraph, None for a plain one, or
None for the whole chapter when nothing in it is formatted. An entry, every key optional:

	{"kind": "heading" | "subheading" | "quote" | "bullet" | "number" | "break" | "image",
	 "center": True,
	 "marks": [[from, to, "bi"], ...],
	 "img": {"src": url, "w": px, "h": px}}

Marks are b bold, i italic, u underline, s strikethrough, in that order. `from` and `to` count UTF-16
code units, as JavaScript string indices do, so the apps slice with them as they are. A run of
"number" paragraphs is one list, counted from 1. A break's text is SCENE_BREAK, which older apps
show as it is. An "image" paragraph is an illustration: `img` is a picture uploaded to the book
(its size in pixels comes from the upload, not from the app), and its text, which may be empty, is
the caption.

Stored, a chapter's text is the plain list when it has no formatting (as before formatting existed),
else {"p": paragraphs, "f": format}.
"""

from collections.abc import Callable

KINDS = ("heading", "subheading", "quote", "bullet", "number", "break", "image")
MARK_ORDER = "bius"
SCENE_BREAK = "* * *"
# Runs of marks in one paragraph.
MARKS_MAX = 2000


class FormatInvalid(ValueError):
	pass


def _units(ch: str) -> int:
	return 2 if ord(ch) > 0xFFFF else 1


def clean_text(p: str) -> tuple[str, list[int]]:
	"""Tidy one paragraph's text: line breaks inside it (verse) stay, blank lines go, and other runs of
	white space become one space, with none at either end of a line.

	Returns the text and, for every UTF-16 offset in `p` and its end, the offset it lands on in the
	text, so marks made on `p` can follow it.
	"""
	out: list[str] = []
	where: list[int] = []
	new = 0
	space = newline = line_text = False
	for ch in p:
		w = _units(ch)
		where.extend([new] * w)
		if ch == "\r":
			continue
		if ch == "\n":
			newline = newline or line_text
			space = line_text = False
			continue
		if ch.isspace():
			space = space or line_text
			continue
		if newline:
			out.append("\n")
			new += 1
		elif space:
			out.append(" ")
			new += 1
		newline = space = False
		# The character lands after the separator just written.
		where[-w:] = [new] * w
		out.append(ch)
		new += w
		line_text = True
	where.append(new)
	return "".join(out), where


def _clean_marks(raw: object, where: list[int]) -> list[list]:
	"""Marks moved onto the cleaned text, then made sorted, unbroken by overlaps and merged where
	neighbours carry the same letters."""
	if not isinstance(raw, list):
		raise FormatInvalid("Marks must be a list of [from, to, marks].")
	if len(raw) > MARKS_MAX:
		raise FormatInvalid(f"A paragraph can have up to {MARKS_MAX:,} runs of formatting.")
	last = len(where) - 1
	runs: list[tuple[int, int, str]] = []
	for item in raw:
		if not (isinstance(item, (list, tuple)) and len(item) == 3):
			raise FormatInvalid("Marks must be a list of [from, to, marks].")
		a, b, m = item
		if not (isinstance(a, int) and isinstance(b, int) and isinstance(m, str)):
			raise FormatInvalid("Marks must be a list of [from, to, marks].")
		letters = "".join(c for c in MARK_ORDER if c in m)
		a, b = where[max(0, min(a, last))], where[max(0, min(b, last))]
		if letters and a < b:
			runs.append((a, b, letters))
	if not runs:
		return []
	starts: dict[int, list[str]] = {}
	ends: dict[int, list[str]] = {}
	for a, b, letters in runs:
		starts.setdefault(a, []).append(letters)
		ends.setdefault(b, []).append(letters)
	points = sorted(starts.keys() | ends.keys())
	on = dict.fromkeys(MARK_ORDER, 0)
	out: list[list] = []
	for x, y in zip(points, points[1:]):
		for letters in ends.get(x, ()):
			for c in letters:
				on[c] -= 1
		for letters in starts.get(x, ()):
			for c in letters:
				on[c] += 1
		key = "".join(c for c in MARK_ORDER if on[c] > 0)
		if not key:
			continue
		if out and out[-1][1] == x and out[-1][2] == key:
			out[-1][1] = y
		else:
			out.append([x, y, key])
	return out


# The size of an uploaded picture from its URL, or None when the book has no such picture.
ImageSize = Callable[[str], tuple[int, int] | None]


def _clean_img(raw: object, image: ImageSize | None) -> dict:
	src = raw.get("src") if isinstance(raw, dict) else None
	size = image(src) if image and isinstance(src, str) else None
	if size is None:
		raise FormatInvalid("An illustration has to be a picture uploaded to this book.")
	return {"src": src, "w": size[0], "h": size[1]}


def clean_chapter(
	paragraphs: list[str], format: list | None = None, image: ImageSize | None = None
) -> tuple[list[str], list | None]:
	"""Tidy a chapter's paragraphs and their formatting together: empty paragraphs go with their entry,
	marks follow the text as white space collapses, unknown mark letters drop. Returns the paragraphs
	and the format, None when nothing is formatted.

	`image` gives the size of each picture the chapter may show; without it, illustrations are refused.
	An illustration stays even with no caption."""
	if format is not None and len(format) != len(paragraphs):
		raise FormatInvalid("The formatting doesn't line up with the paragraphs.")
	out_p: list[str] = []
	out_f: list[dict | None] = []
	for i, p in enumerate(paragraphs):
		f = format[i] if format is not None else None
		if f is not None and not isinstance(f, dict):
			raise FormatInvalid("Each paragraph's formatting must be an object or null.")
		f = f or {}
		kind = f.get("kind")
		if kind is not None and kind not in KINDS:
			raise FormatInvalid(f"“{kind}” isn't a kind of paragraph bookd knows.")
		if kind == "break":
			out_p.append(SCENE_BREAK)
			out_f.append({"kind": "break"})
			continue
		text, where = clean_text(str(p))
		if not text and kind != "image":
			continue
		entry: dict = {}
		if kind:
			entry["kind"] = kind
		if kind == "image":
			entry["img"] = _clean_img(f.get("img"), image)
		elif f.get("center") is True:
			entry["center"] = True
		marks = _clean_marks(f.get("marks") or [], where)
		if marks:
			entry["marks"] = marks
		out_p.append(text)
		out_f.append(entry or None)
	return out_p, (out_f if any(out_f) else None)


def kind_of(format: list | None, i: int) -> str | None:
	return format[i].get("kind") if format and i < len(format) and format[i] else None


def is_break(format: list | None, i: int) -> bool:
	return kind_of(format, i) == "break"


def images(format: list | None) -> list[str]:
	"""The pictures a chapter shows, in order."""
	return [f["img"]["src"] for f in format or [] if f and f.get("kind") == "image" and f.get("img")]


def count_words(paragraphs: list[str], format: list | None = None) -> int:
	"""Words in the chapter; scene breaks aren't words."""
	return sum(len(p.split()) for i, p in enumerate(paragraphs) if not is_break(format, i))


def pack(paragraphs: list[str], format: list | None = None) -> list | dict:
	"""The stored shape of a chapter's text."""
	return {"p": paragraphs, "f": format} if format else paragraphs


def unpack(value: list | dict | None) -> dict:
	"""{"paragraphs": [...], "format": [...] or None} from the stored shape, old or new."""
	if isinstance(value, dict):
		return {"paragraphs": value.get("p") or [], "format": value.get("f") or None}
	return {"paragraphs": value or [], "format": None}


def segments(text: str, marks: list | None) -> list[tuple[str, str]]:
	"""The text cut where its marks start and end: [(piece, letters)], letters "" for plain pieces."""
	if not marks:
		return [(text, "")]
	# UTF-16 offset -> index in the Python string.
	at: dict[int, int] = {}
	u = 0
	for i, ch in enumerate(text):
		at[u] = i
		u += _units(ch)
	at[u] = len(text)
	out: list[tuple[str, str]] = []
	pos = 0
	for a, b, letters in marks:
		a, b = at.get(a), at.get(b)
		if a is None or b is None or a < pos or b <= a:
			continue
		if a > pos:
			out.append((text[pos:a], ""))
		out.append((text[a:b], letters))
		pos = b
	if pos < len(text):
		out.append((text[pos:], ""))
	return out
