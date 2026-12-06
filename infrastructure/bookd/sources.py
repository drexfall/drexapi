import html
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import requests

RAW = "https://raw.githubusercontent.com/standardebooks"
UA = {"User-Agent": "bookd-seed/0.2 (catalog import)"}


@dataclass
class Chapter:
	title: str
	paragraphs: list[str]

	@property
	def words(self) -> int:
		return len(" ".join(self.paragraphs).split())


@dataclass
class Book:
	title: str
	author: str
	description: str
	cover_url: str
	chapters: list[Chapter] = field(default_factory=list)


@dataclass
class Track:
	idx: int
	title: str
	url: str
	duration_sec: int | None


def fetch_text(url: str, attempts: int = 3) -> str:
	for i in range(1, attempts + 1):
		try:
			res = requests.get(url, headers=UA, timeout=30)
			res.raise_for_status()
			return res.text
		except requests.RequestException:
			if i >= attempts:
				raise
			time.sleep(0.5 * i)
	raise AssertionError("unreachable")


def strip_tags(s: str) -> str:
	s = re.sub(r"<br\s*/?>", " ", s)
	s = re.sub(r"<[^>]+>", "", s)
	s = html.unescape(s).replace("\u2060", "")  # word joiner
	return re.sub(r"\s+", " ", s).strip()


def _tag(xml: str, name: str) -> str | None:
	m = re.search(rf"<{name}[^>]*>([\s\S]*?)</{name}>", xml)
	return strip_tags(m.group(1)) if m else None


# Paragraphs, and the table rows plays are set in (persona cell, then the line), in reading order.
_BLOCK = re.compile(r"<p(?:\s[^>]*)?>([\s\S]*?)</p>|<tr(?:\s[^>]*)?>([\s\S]*?)</tr>")


def _block_text(m: re.Match) -> str:
	if m.group(1) is not None:
		return strip_tags(m.group(1))
	cells = re.findall(r"<td([^>]*)(?:/>|>([\s\S]*?)</td>)", m.group(2))
	persona = [strip_tags(text or "") for attrs, text in cells if "z3998:persona" in attrs]
	rest = [strip_tags(text or "") for attrs, text in cells if "z3998:persona" not in attrs]
	line = " ".join(t for t in rest if t)
	if persona and persona[0] and line:
		return f"{persona[0].upper()}: {line}"
	return line or " ".join(persona)


def parse_chapter(xhtml: str) -> Chapter | None:
	# Body text is marked bodymatter on <body> or, in some editions, on the <section> inside it.
	types = " ".join(re.findall(r'<(?:body|section|article)[^>]*epub:type="([^"]*)"', xhtml))
	if "bodymatter" not in types or re.search(r"\b(front|back)matter\b", types):
		return None
	paragraphs = [p for p in (_block_text(m) for m in _BLOCK.finditer(xhtml)) if p]
	# Part dividers ("Book II") carry a heading and little else.
	if len(" ".join(paragraphs).split()) < 80:
		return None
	title = _tag(xhtml, "title") or "Chapter"
	if re.fullmatch(r"[IVXLCDM]+|\d+", title):
		title = f"Chapter {title}"
	return Chapter(title=title, paragraphs=paragraphs)


def load_book(repo: str, slug: str) -> Book:
	base = f"{RAW}/{repo}/master"
	opf = fetch_text(f"{base}/src/epub/content.opf")
	title = _tag(opf, "dc:title") or slug
	author = " & ".join(strip_tags(m) for m in re.findall(r"<dc:creator[^>]*>([\s\S]*?)</dc:creator>", opf))
	# dc:description holds entity-escaped HTML paragraphs.
	raw = re.search(r"<dc:description[^>]*>([\s\S]*?)</dc:description>", opf)
	description = "\n\n".join(p for p in (strip_tags(x) for x in html.unescape(raw.group(1) if raw else "").split("</p>")) if p)

	href_by_id = {}
	for item in re.findall(r"<item [^>]*>", opf):
		iid, href = re.search(r'id="([^"]+)"', item), re.search(r'href="([^"]+)"', item)
		if iid and href:
			href_by_id[iid.group(1)] = href.group(1)
	spine = [
		h for h in (href_by_id.get(i) for i in re.findall(r'<itemref [^>]*idref="([^"]+)"', opf))
		if h and h.endswith(".xhtml")
	]
	with ThreadPoolExecutor(max_workers=6) as pool:
		files = list(pool.map(lambda h: fetch_text(f"{base}/src/epub/{h}"), spine))
	chapters = [c for c in map(parse_chapter, files) if c]

	# The book's page, e.g. standardebooks.org/ebooks/<author>/<title>[/<illustrator>].
	# Read from the OPF: the repo name leaves out illustrators and translators.
	page = re.search(r"<dc:identifier[^>]*>(https://standardebooks\.org/ebooks/[^<]+)</dc:identifier>", opf)
	page_url = page.group(1) if page else f"https://standardebooks.org/ebooks/{'/'.join(repo.split('_'))}"
	return Book(title=title, author=author, description=description,
				cover_url=f"{page_url}/downloads/cover-thumbnail.jpg", chapters=chapters)


def load_narration(title: str, author: str, librivox_title: str | None = None, language: str = "English") -> list[Track]:
	# LibriVox files "The War of the Worlds" as "War of the Worlds", with straight quotes.
	lookup = re.sub(r"^(the|a|an)\s+", "", (librivox_title or title).replace("‘", "'").replace("’", "'"), flags=re.I)
	try:
		res = requests.get(
			"https://librivox.org/api/feed/audiobooks/",
			params={"title": f"^{lookup}", "extended": 1, "format": "json", "limit": 10},
			headers=UA, timeout=30,
		)
		res.raise_for_status()
		found = res.json().get("books") or []
	except (requests.RequestException, ValueError) as exc:
		print(f"  narration lookup failed: {exc}")
		return []
	last_name = (author.split() or [""])[-1].lower()
	usable = [
		b for b in found
		if b.get("language") == language
		and b.get("sections")
		and any((a.get("last_name") or "").lower() == last_name for a in b.get("authors") or [])
	]
	# Prefer the plain recording over "(Dramatic Reading)" or abridged retellings.
	match = next((b for b in usable if (b.get("title") or "").strip().lower() == lookup.lower()), usable[0] if usable else None)
	if not match:
		return []
	sections = [s for s in match["sections"] if s.get("listen_url")]
	return [
		Track(
			idx=i,
			title=(s.get("title") or "").strip() or f"Part {i + 1}",
			url=re.sub(r"^http:", "https:", s["listen_url"]),
			duration_sec=int(s["playtime"]) if str(s.get("playtime", "")).isdigit() and int(s["playtime"]) else None,
		)
		for i, s in enumerate(sections)
	]
