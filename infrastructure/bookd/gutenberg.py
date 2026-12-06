"""Project Gutenberg: the offline catalog for discovery, each book's HTML for text.

Gutenberg's licence lets anyone use the public-domain texts as long as the Project Gutenberg
name and licence are removed; parse_html drops the header and footer blocks that carry them,
and nothing here keeps the name.
"""

import csv
import gzip
import re
from dataclasses import dataclass
from pathlib import Path

from infrastructure.bookd import http, wikidata
from infrastructure.bookd.text import Book, blocks, chapters_from_blocks, parse_html, shape

CATALOG_URL = "https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz"
SEARCH_URL = "https://www.gutenberg.org/ebooks/search/"
CACHE = Path(__file__).resolve().parents[2] / "data" / "bookd" / "cache"

# People whose work is in the text. Illustrators, engravers and the like don't count: images are dropped.
_TEXT_ROLES = {"", "Translator", "Editor", "Contributor", "Author of introduction, etc.", "Commentator",
			   "Annotator", "Adapter", "Compiler", "Dubious author", "Librettist", "Other", "Unknown role"}

# Bookshelf categories worth reading in an app, and the bookd genre each feeds.
_GENRES = {
	"Category: Novels": None,
	"Category: Historical Novels": None,
	"Category: Classics of Literature": "Classics",
	"Category: Adventure": "Adventure",
	"Category: Romance": "Romance",
	"Category: Crime, Thrillers and Mystery": "Mystery",
	"Category: Science-Fiction & Fantasy": "Science Fiction",
	"Category: Humour": "Humour",
	"Category: Poetry": "Poetry",
	"Category: Plays/Films/Dramas": "Drama",
	"Category: Short Stories": "Short Stories",
	"Category: Mythology, Legends & Folklore": "Myths & Folklore",
	"Category: Children & Young Adult Reading": "Children's",
	"Category: Philosophy & Ethics": "Philosophy",
	"Category: Essays, Letters & Speeches": "Essays",
	"Category: Biographies": "Biography",
	"Category: Travel Writing": "Travel",
	"Category: Religion/Spirituality": "Spirituality",
}
_SUBJECT_GENRES = [
	(re.compile(r"horror|ghost stories|gothic", re.I), "Horror"),
	(re.compile(r"detective|mystery", re.I), "Mystery"),
	(re.compile(r"fantasy|fairy tales", re.I), "Fantasy"),
	(re.compile(r"science fiction", re.I), "Science Fiction"),
	(re.compile(r"satire", re.I), "Satire"),
	(re.compile(r"love stories", re.I), "Romance"),
]


@dataclass
class Person:
	name: str
	role: str
	born: int | None
	died: int | None


_PERSON = re.compile(r"^(?P<name>.*?)(?:,\s*(?P<dates>(?:BCE?\s*)?-?\d*\??\s*(?:BCE)?\s*-\s*\d*\??(?:\s*BCE)?|active [^;\[]*|\d{3,4}\??))?\s*(?:\[(?P<role>[^\]]+)\])?$")


def _year(s: str | None, bce: bool) -> int | None:
	m = re.search(r"\d{1,4}", s or "")
	if not m:
		return None
	y = int(m.group(0))
	return -y if bce else y


def parse_people(field: str) -> list[Person]:
	out = []
	for part in filter(None, (p.strip() for p in field.split(";"))):
		m = _PERSON.match(part)
		name, dates, role = (m.group("name"), m.group("dates") or "", m.group("role") or "") if m else (part, "", "")
		born = died = None
		if "-" in dates and not dates.startswith("active"):
			b, _, d = dates.partition("-")
			bce = "BC" in dates
			born, died = _year(b, bce), _year(d, bce and "BC" in d or bce and "BC" not in b)
		out.append(Person(name.strip().rstrip(","), role.strip(), born, died))
	return out


# Languages that put the family name first: "Lu, Xun" reads "Lu Xun", not "Xun Lu".
FAMILY_FIRST = {"zh", "ja", "ko", "hu", "vi"}


def display_name(name: str, lang: str = "") -> str:
	""""Hugo, Victor" -> "Victor Hugo"; "Hugo, Victor (Victor Marie)" -> "Victor Hugo"."""
	name = re.sub(r"\s*\([^)]*\)", "", name).strip()
	if "," in name:
		last, _, first = name.partition(",")
		first = first.strip().split(",")[0].strip()
		return (f"{last.strip()} {first}" if lang in FAMILY_FIRST else f"{first} {last.strip()}").strip()
	return name


def free_in_india(people: list[Person]) -> bool:
	text_people = [p for p in people if p.role in _TEXT_ROLES]
	if not text_people:
		return False
	return all(wikidata.public_domain_in_india((p.born, p.died)) for p in text_people)


@dataclass
class Found:
	id: int
	lang: str
	title: str
	author: str
	author_death: int | None
	genres: list[str]
	rank: int | None  # position in Gutenberg's most-downloaded list for the language, if on it


def _genres(shelves: str, subjects: str) -> list[str] | None:
	"""bookd genres, or None if the book isn't literature (periodicals, manuals, dictionaries…)."""
	cats = [c.strip() for c in shelves.split(";")]
	literary = [c for c in cats if c in _GENRES]
	subj_literary = re.search(r"fiction|poetry|drama|stories|tales|novel|plays|comed|traged", subjects, re.I)
	if not literary and not subj_literary:
		return None
	out = [g for c in literary if (g := _GENRES[c])]
	out += [g for rx, g in _SUBJECT_GENRES if rx.search(subjects)]
	if "Science-Fiction & Fantasy" in shelves and re.search(r"fantasy|fairy", subjects, re.I):
		out.append("Fantasy")
	return list(dict.fromkeys(out)) or ["Classics"]


def load_catalog() -> list[dict]:
	CACHE.mkdir(parents=True, exist_ok=True)
	path = CACHE / "pg_catalog.csv.gz"
	if not path.exists():
		path.write_bytes(http.get(CATALOG_URL, timeout=300).content)
	with gzip.open(path, "rt", encoding="utf-8") as f:
		return list(csv.DictReader(f))


def popular_ids(lang: str, pages: int) -> list[int]:
	"""Gutenberg's own most-downloaded order for a language, 25 a page."""
	ids: list[int] = []
	for page in range(pages):
		try:
			markup = http.get_text(SEARCH_URL, params={"query": f"l.{lang}", "sort_order": "downloads",
														"start_index": page * 25 + 1})
		except Exception:
			break
		got = [int(x) for x in re.findall(r'<li class="booklink">\s*<a[^>]*href="/ebooks/(\d+)"', markup)]
		if not got:
			break
		ids.extend(i for i in got if i not in ids)
	return ids


# How deep to read Gutenberg's most-downloaded list per language (25 a page). It only orders the
# books: the rest follow in catalog-number order.
RANK_PAGES = 200


def discover(langs: list[str], log=print) -> list[Found]:
	"""For each language code, every free-in-India literary text, most downloaded first."""
	rows = [r for r in load_catalog() if r["Type"] == "Text" and r["Language"] in langs]
	out: list[Found] = []
	for lang in langs:
		ranked = popular_ids(lang, pages=RANK_PAGES)
		rank_of = {i: n for n, i in enumerate(ranked)}
		mine = sorted((r for r in rows if r["Language"] == lang),
					  key=lambda r: (rank_of.get(int(r["Text#"]), 10**6), int(r["Text#"])))
		taken = 0
		seen_titles: set[str] = set()
		for r in mine:
			people = parse_people(r["Authors"])
			if not free_in_india(people):
				continue
			genres = _genres(r["Bookshelves"], r["Subjects"])
			if genres is None:
				continue
			title = re.sub(r"\s+", " ", r["Title"]).strip()
			# Gutenberg's own omnibus compilations carry its name, which its licence keeps off resold texts;
			# the works in them are listed one by one anyway.
			if re.search(r"project gutenberg", title, re.I):
				continue
			authors = [p for p in people if p.role == ""] or [p for p in people if p.role in _TEXT_ROLES][:1]
			author = " & ".join(display_name(p.name, lang) for p in authors[:3])
			key = f"{title.lower()}|{author.lower()}"
			if key in seen_titles:
				continue
			seen_titles.add(key)
			deaths = [p.died for p in people if p.role in _TEXT_ROLES and p.died is not None]
			out.append(Found(int(r["Text#"]), lang, title, author, max(deaths) if deaths else None,
							 genres, rank_of.get(int(r["Text#"]))))
			taken += 1
		log(f"  gutenberg {lang}: {taken} books ({len(ranked)} ranked by downloads)")
	return out


# --- loading one book ---

_START = re.compile(r"\*\*\*\s*START OF (THE|THIS) PROJECT GUTENBERG", re.I)
_END = re.compile(r"\*\*\*\s*END OF (THE|THIS) PROJECT GUTENBERG", re.I)
_BOILER = re.compile(r"project gutenberg|gutenberg\.org|gutenberg-tm|\bpglaf\b", re.I)


def load(pg_id: int, *, title: str, author: str, lang: str) -> Book:
	markup = http.get_text(f"https://www.gutenberg.org/cache/epub/{pg_id}/pg{pg_id}-images.html", timeout=120)
	items = blocks(parse_html(markup))
	# Older files keep the licence inline between *** START / *** END markers.
	start = next((i for i, (_, t) in enumerate(items) if _START.search(t)), -1)
	end = next((i for i, (_, t) in enumerate(items) if _END.search(t)), len(items))
	items = [(k, t) for k, t in items[start + 1:end] if not _BOILER.search(t)]
	# The title page repeats the title as a heading; chapters start at the next heading.
	chapters = shape(chapters_from_blocks(items, fallback_title=title))
	return Book(title=title, author=author, description="", cover_url=None, chapters=chapters, language=lang)
