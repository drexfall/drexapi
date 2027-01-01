"""Formatted chapter text: plain paragraphs, with each paragraph's formatting beside them.

A chapter is kept and sent as `paragraphs`, plain strings that search, read-aloud, word counts and
older apps use as they always have, and `format`: one entry per paragraph, None for a plain one, or
None for the whole chapter when nothing in it is formatted. An entry, every key optional:

	{"kind": "heading" | "subheading" | "quote" | "bullet" | "number" | "break" | "image",
	 "center": True,
	 "marks": [[from, to, "bi"], ...],
	 "styles": [[from, to, {"ink": "red", "highlight": "yellow", "size": 18}], ...],
	 "img": {"src": url, "w": px, "h": px}}

Marks are b bold, i italic, u underline, s strikethrough, in that order. Styles are a run's text
colour, the colour behind it and its size in points (INK_COLORS, HIGHLIGHT_COLORS and TEXT_SIZES in
domain.bookd.look), any of the three; one left out is its paragraph's own. `from` and `to` count
UTF-16 code units, as JavaScript string indices do, so the apps slice with them as they are. A run of
"number" paragraphs is one list, counted from 1. A break's text is SCENE_BREAK, which older apps
show as it is. An "image" paragraph is an illustration: `img` is a picture uploaded to the book (its
size in pixels comes from the upload, not from the app), and its text, which may be empty, is the
caption.

Stored, a chapter's text is the plain list when it has no formatting (as before formatting existed),
else {"p": paragraphs, "f": format}.
"""

from collections.abc import Callable
from typing import Any

from domain.bookd.look import HIGHLIGHT_COLORS, INK_COLORS, TEXT_SIZES

KINDS = ("heading", "subheading", "quote", "bullet", "number", "break", "image")
MARK_ORDER = "bius"
SCENE_BREAK = "* * *"
# Runs of marks, or of styles, in one paragraph.
MARKS_MAX = 2000
_STYLES = {
	"ink": (tuple(INK_COLORS), "a text colour"),
	"highlight": (tuple(HIGHLIGHT_COLORS), "a highlight colour"),
	"size": (TEXT_SIZES, "a font size"),
}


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


def _moved(raw: object, where: list[int], name: str, value: type) -> list[tuple[int, int, Any]]:
	"""The runs in `raw`, a list of [from, to, value], moved onto the cleaned text. Empty ones go."""
	wrong = f"{name} must be a list of [from, to, {name.lower()}]."
	if not isinstance(raw, list):
		raise FormatInvalid(wrong)
	if len(raw) > MARKS_MAX:
		raise FormatInvalid(f"A paragraph can have up to {MARKS_MAX:,} runs of formatting.")
	last = len(where) - 1
	out = []
	for item in raw:
		if not (isinstance(item, (list, tuple)) and len(item) == 3):
			raise FormatInvalid(wrong)
		a, b, v = item
		if not (isinstance(a, int) and isinstance(b, int) and isinstance(v, value)):
			raise FormatInvalid(wrong)
		a, b = where[max(0, min(a, last))], where[max(0, min(b, last))]
		if a < b:
			out.append((a, b, v))
	return out


def _clean_marks(raw: object, where: list[int]) -> list[list]:
	"""Marks moved onto the cleaned text, then made sorted, unbroken by overlaps and merged where
	neighbours carry the same letters."""
	runs = []
	for a, b, m in _moved(raw, where, "Marks", str):
		letters = "".join(c for c in MARK_ORDER if c in m)
		if letters:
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


def _clean_styles(raw: object, where: list[int]) -> list[list]:
	"""Styles moved onto the cleaned text, sorted, and merged where neighbours are the same. Text under
	two of them keeps the one that starts first."""
	out: list[list] = []
	for a, b, value in sorted(_moved(raw, where, "Styles", dict), key=lambda run: run[:2]):
		style = {}
		for key, (known, what) in _STYLES.items():
			pick = value.get(key)
			if pick is None:
				continue
			if pick not in known:
				raise FormatInvalid(f"“{pick}” isn't {what} bookd has.")
			style[key] = pick
		if out:
			a = max(a, out[-1][1])
		if not style or a >= b:
			continue
		if out and out[-1][1] == a and out[-1][2] == style:
			out[-1][1] = b
		else:
			out.append([a, b, style])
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
	marks and styles follow the text as white space collapses, unknown mark letters drop. Returns the
	paragraphs and the format, None when nothing is formatted.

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
		styles = _clean_styles(f.get("styles") or [], where)
		if styles:
			entry["styles"] = styles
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


def segments(text: str, f: dict | None = None) -> list[tuple[str, str, dict]]:
	"""A paragraph's text cut where its marks and styles start and end: [(piece, letters, style)],
	with "" and {} on plain pieces."""
	marks, styles = (f or {}).get("marks") or [], (f or {}).get("styles") or []
	if not marks and not styles:
		return [(text, "", {})]
	# UTF-16 offset -> index in the Python string.
	at: dict[int, int] = {}
	u = 0
	for i, ch in enumerate(text):
		at[u] = i
		u += _units(ch)
	at[u] = len(text)
	runs = [[(at[a], at[b], v) for a, b, v in kind if a in at and b in at and a < b] for kind in (marks, styles)]
	cuts = sorted({0, len(text), *(cut for kind in runs for a, b, _ in kind for cut in (a, b))})
	out: list[tuple[str, str, dict]] = []
	nexts = [0, 0]
	for x, y in zip(cuts, cuts[1:]):
		on: list = ["", {}]
		for k, kind in enumerate(runs):
			while nexts[k] < len(kind) and kind[nexts[k]][1] <= x:
				nexts[k] += 1
			if nexts[k] < len(kind) and kind[nexts[k]][0] <= x:
				on[k] = kind[nexts[k]][2]
		out.append((text[x:y], on[0], on[1]))
	return out
