"""Wikisource: discovery through author pages, text through the MediaWiki parse API.

Discovery: every page in a wiki's Author namespace that is linked to Wikidata gives the author's
birth and death years; authors who are public domain in India (wikidata.public_domain_in_india)
contribute the main-namespace pages their author page links to. Each of those root pages is one
book; its subpages ("Title/1", "Title/2", …) are its chapters.
"""

import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from infrastructure.bookd import http, wikidata
from infrastructure.bookd.text import Book, Chapter, blocks, chapters_from_blocks, count_words, parse_html, shape

# Author namespace per wiki (it has no canonical name on most of these wikis, so it is listed here).
AUTHOR_NS: dict[str, int] = {
	"bn": 100, "hi": 100, "ta": 102, "ml": 100, "te": 102, "kn": 102, "mr": 102, "gu": 108,
	"sa": 102, "pa": 100, "as": 102, "ur": 102,
}
# More than this many subpages: an encyclopaedia or a multi-volume corpus, not one book.
MAX_SUBPAGES = 500
MIN_BOOK_WORDS = 1_500


def _api(lang: str, **params) -> dict:
	params = {"format": "json", "formatversion": 2, "action": "query", **params}
	# POST: fifty Indic titles, percent-encoded, overflow a URL.
	return http.get_json(f"https://{lang}.wikisource.org/w/api.php", data=params, timeout=90)


def _query_all(lang: str, **params):
	"""Yield each result page of a query, following continuation."""
	cont: dict = {}
	while True:
		d = _api(lang, **params, **cont)
		yield d
		if "continue" not in d:
			return
		cont = d["continue"]


@dataclass
class Found:
	lang: str
	title: str
	author: str
	author_death: int | None
	author_birth: int | None


def discover(lang: str, log=print) -> list[Found]:
	ns = AUTHOR_NS[lang]
	authors: dict[str, str] = {}  # author page title -> qid
	for d in _query_all(lang, generator="allpages", gapnamespace=ns, gaplimit="max",
						gapfilterredir="nonredirects", prop="pageprops", ppprop="wikibase_item"):
		for p in d.get("query", {}).get("pages", []):
			qid = p.get("pageprops", {}).get("wikibase_item")
			if qid:
				authors[p["title"]] = qid
	years = wikidata.life_years(list(authors.values()))
	free = {t: years[q] for t, q in authors.items() if wikidata.public_domain_in_india(years.get(q))}
	log(f"  {lang}: {len(authors)} author pages on Wikidata, {len(free)} public domain in India")

	# Works each free author's page links to, first author wins.
	works: dict[str, Found] = {}
	titles = sorted(free)
	for i in range(0, len(titles), 50):
		batch = titles[i:i + 50]
		for d in _query_all(lang, titles="|".join(batch), prop="links", plnamespace=0, pllimit="max"):
			for p in d.get("query", {}).get("pages", []):
				born, died = free.get(p["title"], (None, None))
				name = p["title"].split(":", 1)[-1]
				for link in p.get("links", []):
					root = link["title"].split("/", 1)[0].strip()
					if root and root not in works:
						works[root] = Found(lang, root, name, died, born)

	# Resolve redirects and drop pages that don't exist; one entry per target.
	found: dict[str, Found] = {}
	roots = list(works)
	for i in range(0, len(roots), 50):
		batch = roots[i:i + 50]
		d = _api(lang, titles="|".join(batch), redirects=1, prop="info")
		q = d.get("query", {})
		redirect = {r["from"]: r["to"] for r in q.get("redirects", [])}
		normal = {n["from"]: n["to"] for n in q.get("normalized", [])}
		exists = {p["title"] for p in q.get("pages", []) if not p.get("missing") and not p.get("invalid") and p.get("ns") == 0}
		for t in batch:
			target = redirect.get(normal.get(t, t), normal.get(t, t))
			if target in exists and target not in found and "/" not in target:
				f = works[t]
				found[target] = Found(lang, target, f.author, f.author_death, f.author_birth)
	log(f"  {lang}: {len(found)} works")
	return list(found.values())


# --- loading one book ---


def _parse(lang: str, page: str) -> dict:
	return _api(lang, action="parse", page=page, redirects=1, prop="text|displaytitle", disablelimitreport=1)["parse"]


def _render(lang: str, page: str) -> str:
	"""A page's parsed HTML from the parser cache; much quicker than action=parse for transclusions."""
	return http.get_text(f"https://{lang}.wikisource.org/w/index.php", params={"title": page, "action": "render"}, timeout=90)


def _wiki_links(markup: str) -> list[str]:
	out = []
	for href in re.findall(r'href="(?://[a-z.-]+)?/wiki/([^"#?]+)', markup):
		out.append(urllib.parse.unquote(href).replace("_", " "))
	return out


def _next_link(markup: str) -> str | None:
	m = re.search(r'id="headernext"[\s\S]{0,400}?href="(?://[a-z.-]+)?/wiki/([^"#?]+)"', markup)
	return urllib.parse.unquote(m.group(1)).replace("_", " ") if m else None


def _ws_data(markup: str, key: str) -> str | None:
	m = re.search(rf'id="ws-{key}"[^>]*>([^<]+)<', markup)
	return m.group(1).strip() if m else None


def _natural(title: str):
	return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", title) if x]


def _subpages(lang: str, root: str) -> list[str]:
	out: list[str] = []
	for d in _query_all(lang, list="allpages", apprefix=f"{root}/", apnamespace=0, aplimit="max",
						apfilterredir="nonredirects"):
		out.extend(p["title"] for p in d.get("query", {}).get("allpages", []))
		if len(out) > MAX_SUBPAGES:
			break
	return out


def _order(root: str, root_html: str, pages: dict[str, str]) -> list[str]:
	"""Reading order: the header's "next" chain or the root page's links, whichever covers more."""
	names = set(pages)
	chain: list[str] = []
	nxt = _next_link(root_html)
	while nxt in names and nxt not in chain:
		chain.append(nxt)
		nxt = _next_link(pages[nxt])
	linked: list[str] = []
	for t in _wiki_links(root_html):
		if t in names and t not in linked:
			linked.append(t)
	best = chain if len(chain) >= len(linked) else linked
	rest = sorted(names - set(best), key=_natural)
	return best + rest


def _chapter_title(page: str, root: str) -> str:
	tail = page[len(root) + 1:] if page.startswith(root + "/") else page
	tail = tail.replace("/", " · ").strip()
	return f"Chapter {int(tail)}" if tail.isdigit() else tail


def load(lang: str, title: str, author_hint: str = "") -> Book:
	root = _parse(lang, title)
	root_title, root_html = root["title"], root["text"]
	subs = _subpages(lang, root_title)
	if len(subs) > MAX_SUBPAGES:
		raise ValueError(f"{len(subs)}+ subpages: too big for one book")

	chapters: list[Chapter] = []
	root_blocks = blocks(parse_html(root_html))
	if subs:
		with ThreadPoolExecutor(max_workers=2) as pool:
			pages = dict(zip(subs, pool.map(lambda t: _render(lang, t), subs)))
		# The root page is a title page (publisher, price, printer); keep it only for a real preface.
		intro = [t for k, t in root_blocks if k == "p" and count_words(t) >= 8]
		if count_words(" ".join(intro)) >= 150:
			chapters.append(Chapter("Introduction", intro))
		for name in _order(root_title, root_html, pages):
			items = blocks(parse_html(pages[name]))
			paras = [t.replace("\n", " ") if k != "p" else t for k, t in items]
			chapters.append(Chapter(_chapter_title(name, root_title), paras))
	else:
		chapters = chapters_from_blocks(root_blocks, fallback_title=root_title)

	chapters = shape(chapters)
	book = Book(
		title=_ws_data(root_html, "title") or root_title,
		author=_ws_data(root_html, "author") or author_hint,
		description="",
		cover_url=None,
		chapters=chapters,
		language=lang,
	)
	year = _ws_data(root_html, "year") or ""
	m = re.search(r"-?\d{3,4}", year)
	book.year = int(m.group(0)) if m else None
	if book.words < MIN_BOOK_WORDS:
		raise ValueError(f"only {book.words} words")
	return book
