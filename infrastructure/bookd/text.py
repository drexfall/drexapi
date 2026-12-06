"""Book and chapter shapes the importers produce, and the text clean-up they share."""

import re
import unicodedata
from dataclasses import dataclass, field

from lxml import html as lhtml

# Chapters longer than this (in words) are split into parts, so one reader page-turn
# never loads a whole novel's worth of text.
MAX_CHAPTER_WORDS = 14_000
PART_WORDS = 7_000
# Headings and dividers carry a few words; real chapters (and most poems) have more.
MIN_CHAPTER_WORDS = 40
# Consecutive chapters shorter than this (short poems, sayings) are joined into one.
MERGE_BELOW_WORDS = 250

_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿豈-﫿가-힯]")
# Zero-width marks that are typographic noise. ZWJ/ZWNJ (U+200C/D) stay: Indic scripts need them.
_INVISIBLE = dict.fromkeys(map(ord, "​⁠﻿­"), None)


def count_words(text: str) -> int:
	"""Whitespace words, except CJK text, where about two characters make a word."""
	cjk = len(_CJK.findall(text))
	if cjk:
		return len(_CJK.sub(" ", text).split()) + (cjk + 1) // 2
	return len(text.split())


@dataclass
class Chapter:
	title: str
	paragraphs: list[str]

	@property
	def words(self) -> int:
		return count_words(" ".join(self.paragraphs))


@dataclass
class Book:
	title: str
	author: str
	description: str
	cover_url: str | None
	chapters: list[Chapter] = field(default_factory=list)
	language: str = "en"
	year: int | None = None

	@property
	def words(self) -> int:
		return sum(c.words for c in self.chapters)


def clean(s: str) -> str:
	"""Collapse spaces within lines; keep single line breaks (verse) and drop invisible marks."""
	s = unicodedata.normalize("NFC", s.translate(_INVISIBLE)).replace("\r", "")
	lines = [re.sub(r"[ \t 　]+", " ", ln).strip() for ln in s.split("\n")]
	return "\n".join(ln for ln in lines if ln)


# --- HTML ---

_DROP_XPATH = " | ".join([
	"//script", "//style", "//noscript", "//sup[contains(@class,'reference')]",
	"//*[contains(concat(' ',normalize-space(@class),' '),' ws-noexport ')]",
	"//*[contains(concat(' ',normalize-space(@class),' '),' noprint ')]",
	"//*[contains(concat(' ',normalize-space(@class),' '),' mw-editsection ')]",
	"//*[contains(concat(' ',normalize-space(@class),' '),' navbox ')]",
	"//*[contains(concat(' ',normalize-space(@class),' '),' references ')]",
	"//*[contains(concat(' ',normalize-space(@class),' '),' pagenum ')]",
	"//*[contains(concat(' ',normalize-space(@class),' '),' mw-references-wrap ')]",
	"//*[contains(concat(' ',normalize-space(@class),' '),' metadata ')]",
	"//*[@id='headerContainer' or @id='ws-data' or @id='toc' or @role='navigation']",
	"//*[@id='pg-header' or @id='pg-footer' or @id='pg-machine-header' or @id='pg-start-separator' or @id='pg-end-separator']",
	"//*[contains(concat(' ',normalize-space(@class),' '),' pg-boilerplate ')]",
	"//*[contains(@class,'license') or contains(@class,'Licence') or contains(@class,'License')]",
	"//*[contains(translate(@style,' ',''),'display:none')]",
	"//img", "//figure",
])

BLOCKS = {"p", "li", "dd", "dt", "pre", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "td", "div"}
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


def parse_html(markup: str):
	root = lhtml.fromstring(markup)
	for el in root.xpath(_DROP_XPATH):
		parent = el.getparent()
		if parent is None:
			continue
		# Keep the tail text that follows a dropped inline element.
		if el.tail and el.tail.strip():
			prev = el.getprevious()
			if prev is not None:
				prev.tail = (prev.tail or "") + el.tail
			else:
				parent.text = (parent.text or "") + el.tail
		parent.remove(el)
	# Line breaks in the markup are just wrapping; only <br> breaks a line (outside <pre>).
	for el in root.iter():
		if not isinstance(el.tag, str) or el.tag == "pre" or any(a.tag == "pre" for a in el.iterancestors()):
			continue
		if el.text:
			el.text = re.sub(r"\s*\n\s*", " ", el.text)
		if el.tail:
			el.tail = re.sub(r"\s*\n\s*", " ", el.tail)
	for br in root.iter("br"):
		br.tail = "\n" + (br.tail or "")
	return root


def element_text(el) -> str:
	return clean(el.text_content())


def _is_link_list(el, text: str) -> bool:
	"""A table-of-contents line: nearly all of its text is links."""
	linked = sum(len(a.text_content()) for a in el.iter("a"))
	return len(text) > 0 and linked / len(text) > 0.8


def blocks(root) -> list[tuple[str, str]]:
	"""(tag, text) for each block in document order: paragraphs, verse, list items, headings.

	A block with no block inside it is one paragraph. Text and inline elements that sit loose in
	a container (Wikisource verse often does, split by <br>s) become paragraphs at blank lines.
	"""
	out: list[tuple[str, str]] = []
	structural = BLOCKS | set(HEADINGS) | {"section", "article", "center", "table", "tbody", "tr", "ul", "ol", "dl", "body", "main"}

	def has_block_inside(el) -> bool:
		return any(isinstance(d.tag, str) and d.tag in structural for d in el.iterdescendants())

	def flush(buf: list[str]):
		raw = "".join(buf)
		buf.clear()
		for chunk in re.split(r"\n[ \t]*\n", raw):
			t = clean(chunk)
			if t:
				out.append(("p", t))

	def walk(el):
		buf: list[str] = [el.text or ""]
		for child in el:
			if not isinstance(child.tag, str):  # comments, processing instructions
				buf.append(child.tail or "")
				continue
			tag = child.tag
			if tag not in structural and not has_block_inside(child):
				buf.append(child.text_content() + (child.tail or ""))
				continue
			flush(buf)
			if tag in HEADINGS:
				t = element_text(child)
				if t:
					out.append(("h" + tag[1], t))
			elif tag in BLOCKS and not has_block_inside(child):
				t = element_text(child)
				if t and not _is_link_list(child, t):
					# <br><br> inside one block separates stanzas.
					buf.append(child.text_content())
					flush(buf)
			else:
				walk(child)
			buf.append(child.tail or "")
		flush(buf)

	walk(root)
	return out


def paragraphs_of(markup: str) -> list[str]:
	return [t for kind, t in blocks(parse_html(markup)) if kind == "p"]


# --- shaping chapters ---


def _split_long(ch: Chapter) -> list[Chapter]:
	if ch.words <= MAX_CHAPTER_WORDS:
		return [ch]
	parts: list[list[str]] = [[]]
	n = 0
	for p in ch.paragraphs:
		w = count_words(p)
		if n and n + w > PART_WORDS:
			parts.append([])
			n = 0
		parts[-1].append(p)
		n += w
	return [Chapter(f"{ch.title} ({i + 1}/{len(parts)})", ps) for i, ps in enumerate(parts)]


def shape(chapters: list[Chapter]) -> list[Chapter]:
	"""Join runs of tiny chapters, drop empty ones, split very long ones."""
	merged: list[Chapter] = []
	pending: Chapter | None = None
	for ch in chapters:
		ch = Chapter(ch.title.strip()[:160] or "Chapter", [p for p in ch.paragraphs if p])
		if not ch.paragraphs:
			continue
		if pending is None:
			pending = ch
		else:
			# Keep the joined piece's own title as its first line.
			pending = Chapter(pending.title, pending.paragraphs + [ch.title] + ch.paragraphs)
		if pending.words >= MERGE_BELOW_WORDS:
			merged.append(pending)
			pending = None
	if pending is not None:
		if merged and pending.words < MERGE_BELOW_WORDS:
			last = merged.pop()
			merged.append(Chapter(last.title, last.paragraphs + [pending.title] + pending.paragraphs))
		else:
			merged.append(pending)
	out: list[Chapter] = []
	for ch in merged:
		if ch.words >= MIN_CHAPTER_WORDS:
			out.extend(_split_long(ch))
	return out


def chapters_from_blocks(items: list[tuple[str, str]], fallback_title: str = "Chapter") -> list[Chapter]:
	"""Split a run of (tag, text) blocks into chapters at the heading level that marks chapters.

	That is the highest of h1–h4 that occurs at least three times with sections of a readable
	length (a lone h1 is the book's title; a level of "Part"s holds too much each). Failing that,
	the most frequent level that occurs twice. With no usable headings the text is one chapter.
	"""
	total = count_words(" ".join(t for k, t in items if k == "p"))
	counts = {lvl: sum(1 for k, _ in items if k == lvl) for lvl in ("h1", "h2", "h3", "h4")}
	level = next((lvl for lvl, n in counts.items() if n >= 3 and total / n <= MAX_CHAPTER_WORDS), None)
	if level is None:
		top = max(counts, key=lambda k: counts[k])
		level = top if counts[top] >= 2 else None
	chapters: list[Chapter] = []
	cur = Chapter(fallback_title, [])
	for kind, text in items:
		if kind == level:
			if cur.paragraphs:
				chapters.append(cur)
			cur = Chapter(tidy_title(text.replace("\n", " ")), [])
		elif kind == "p":
			cur.paragraphs.append(text)
		elif level is not None and kind > level:
			# A sub-heading inside a chapter reads as its own line.
			cur.paragraphs.append(text.replace("\n", " "))
		elif level is not None and cur.paragraphs:
			# A higher heading ("Part Two") closes the chapter; the next one carries on.
			chapters.append(cur)
			cur = Chapter(tidy_title(text.replace("\n", " ")), [])
	if cur.paragraphs:
		chapters.append(cur)
	return chapters


_ROMAN = re.compile(r"[IVXLCDM]+\.?|\d+\.?", re.I)


def tidy_title(title: str) -> str:
	t = re.sub(r"\s+", " ", title).strip()
	return f"Chapter {t.rstrip('.')}" if _ROMAN.fullmatch(t) else t


def slugify(*parts: str) -> str:
	s = unicodedata.normalize("NFKD", " ".join(parts)).encode("ascii", "ignore").decode()
	s = re.sub(r"[^a-zA-Z0-9]+", "-", s.lower()).strip("-")
	return s[:80].rstrip("-")
