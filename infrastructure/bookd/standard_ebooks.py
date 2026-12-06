"""Standard Ebooks: every book repo on GitHub, checked for India's public domain, read from one tarball.

Their editions and cover art are CC0; the texts are public domain in the US. India counts from the
author's death (and a translator's), so each creator's Wikipedia article is looked up on Wikidata;
a book whose author or translator died too recently, or can't be dated, is left out.
"""

import html
import io
import re
import tarfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import unquote

from infrastructure.bookd import http, wikidata
from infrastructure.bookd.sources import _tag, parse_chapter, strip_tags
from infrastructure.bookd.text import Book, Chapter, shape

ORG = "standardebooks"
RAW = f"https://raw.githubusercontent.com/{ORG}"

_SUBJECTS = {
	"Adventure": "Adventure", "Fantasy": "Fantasy", "Horror": "Horror", "Mystery": "Mystery",
	"Science Fiction": "Science Fiction", "Satire": "Satire", "Poetry": "Poetry", "Drama": "Drama",
	"Shorts": "Short Stories", "Childrens": "Children's", "Comedy": "Humour", "Philosophy": "Philosophy",
	"Biography": "Biography", "Autobiography": "Biography", "Memoir": "Biography", "Travel": "Travel",
	"Spirituality": "Spirituality", "Nonfiction": "Essays",
}


_LCSH = [
	(re.compile(r"detective and mystery|mystery fiction|private investigators", re.I), "Mystery"),
	(re.compile(r"--drama\b|^comedies|\| comedies|tragedies|one-act plays", re.I), "Drama"),
	(re.compile(r"\bpoetry\b|^poems|\| poems|sonnets", re.I), "Poetry"),
	(re.compile(r"short stories", re.I), "Short Stories"),
	(re.compile(r"horror|ghost stories|gothic fiction|vampires", re.I), "Horror"),
	(re.compile(r"science fiction|time travel|interplanetary", re.I), "Science Fiction"),
	(re.compile(r"fantasy fiction|fairy tales|magic--fiction", re.I), "Fantasy"),
	(re.compile(r"adventure stories|sea stories|pirates", re.I), "Adventure"),
	(re.compile(r"love stories|courtship--fiction|man-woman relationships", re.I), "Romance"),
	(re.compile(r"satire|humorous", re.I), "Satire"),
	(re.compile(r"children's stories|juvenile fiction", re.I), "Children's"),
]


@dataclass
class Found:
	repo: str
	title: str
	author: str
	author_death: int | None
	year: int | None
	genres: list[str]
	words: int


def list_repos() -> list[str]:
	repos: list[str] = []
	page = 1
	while True:
		got = http.get_json(f"https://api.github.com/orgs/{ORG}/repos",
							params={"per_page": 100, "page": page, "type": "public"})
		if not got:
			break
		repos.extend(r["name"] for r in got if not r.get("archived") and "_" in r["name"])
		page += 1
	return sorted(repos)


def _creators(opf: str) -> list[tuple[str, str, str | None]]:
	"""(name, role, wikipedia title) for authors and translators."""
	out = []
	for tag in ("dc:creator", "dc:contributor"):
		for m in re.finditer(rf'<{tag} id="([^"]+)">([^<]+)</{tag}>', opf):
			cid, name = m.group(1), html.unescape(m.group(2)).strip()
			roles = re.findall(rf'<meta property="role" refines="#{re.escape(cid)}" scheme="marc:relators">(\w+)</meta>', opf)
			if tag == "dc:creator" and not roles:
				roles = ["aut"]
			role = "aut" if "aut" in roles else "trl" if "trl" in roles else None
			if role is None:
				continue
			wp = re.search(rf'<link href="https://en\.wikipedia\.org/wiki/([^"]+)" refines="#{re.escape(cid)}"', opf)
			out.append((name, role, unquote(wp.group(1)).replace("_", " ") if wp else None))
	return out


def discover(log=print) -> list[Found]:
	repos = list_repos()
	log(f"  standard ebooks: {len(repos)} book repos")

	def opf_of(repo: str) -> str | None:
		try:
			return http.get_text(f"{RAW}/{repo}/master/src/epub/content.opf")
		except Exception:
			return None

	with ThreadPoolExecutor(max_workers=6) as pool:
		opfs = dict(zip(repos, pool.map(opf_of, repos)))

	meta: dict[str, dict] = {}
	articles: list[str] = []
	for repo, opf in opfs.items():
		if not opf:
			continue
		creators = _creators(opf)
		work = re.search(r'<link href="https://en\.wikipedia\.org/wiki/([^"]+)" rel="schema:sameAs"/>', opf)
		work_title = unquote(work.group(1)).replace("_", " ") if work else None
		words = re.search(r'<meta property="se:word-count">(\d+)</meta>', opf)
		# Genres were se:subject; current editions use schema:genre. LCSH subjects fill gaps.
		subjects = re.findall(r'<meta property="(?:se:subject|schema:genre)">([^<]+)</meta>', opf)
		lcsh = " | ".join(html.unescape(x) for x in re.findall(r"<dc:subject[^>]*>([^<]+)</dc:subject>", opf))
		meta[repo] = {
			"title": _tag(opf, "dc:title") or repo,
			"authors": [n for n, r, _ in creators if r == "aut"],
			"creators": creators,
			"work": work_title,
			"words": int(words.group(1)) if words else 0,
			"genres": list(dict.fromkeys(
				[_SUBJECTS[s] for s in subjects if s in _SUBJECTS] + [g for rx, g in _LCSH if rx.search(lcsh)]
			)) or ["Classics"],
		}
		articles += [wp for _, _, wp in creators if wp] + ([work_title] if work_title else [])

	facts = wikidata.by_wikipedia(articles)
	out: list[Found] = []
	dropped = 0
	for repo, m in meta.items():
		dates = [facts.get(wp) if wp else None for _, _, wp in m["creators"]]
		if not m["creators"] or not all(d and wikidata.public_domain_in_india((d["born"], d["died"])) for d in dates):
			dropped += 1
			continue
		deaths = [d["died"] for d in dates if d and d["died"] is not None]
		work = facts.get(m["work"]) if m["work"] else None
		out.append(Found(repo, m["title"], " & ".join(m["authors"]) or "Anonymous", max(deaths) if deaths else None,
						 work["published"] if work else None, m["genres"], m["words"]))
	log(f"  standard ebooks: {len(out)} free in India, {dropped} left out (creator too recent or undated)")
	return out


def load(repo: str) -> Book:
	"""The whole book from one tarball of the repo: one request instead of one per chapter file."""
	raw = http.get(f"https://codeload.github.com/{ORG}/{repo}/tar.gz/HEAD", timeout=300).content
	files: dict[str, str] = {}
	with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
		for member in tar:
			parts = member.name.split("/", 1)
			if len(parts) < 2 or not member.isfile():
				continue
			path = parts[1]
			if path == "src/epub/content.opf" or (path.startswith("src/epub/") and path.endswith(".xhtml")):
				f = tar.extractfile(member)
				if f:
					files[path[len("src/epub/"):]] = f.read().decode("utf-8")
	opf = files["content.opf"]
	title = _tag(opf, "dc:title") or repo
	author = " & ".join(strip_tags(m) for m in re.findall(r"<dc:creator[^>]*>([\s\S]*?)</dc:creator>", opf))
	desc = re.search(r"<dc:description[^>]*>([\s\S]*?)</dc:description>", opf)
	description = "\n\n".join(p for p in (strip_tags(x) for x in html.unescape(desc.group(1) if desc else "").split("</p>")) if p)
	href_by_id = {}
	for item in re.findall(r"<item [^>]*>", opf):
		iid, href = re.search(r'id="([^"]+)"', item), re.search(r'href="([^"]+)"', item)
		if iid and href:
			href_by_id[iid.group(1)] = href.group(1)
	spine = [h for h in (href_by_id.get(i) for i in re.findall(r'<itemref [^>]*idref="([^"]+)"', opf)) if h and h in files]
	chapters = [c for c in (parse_chapter(files[h]) for h in spine) if c]
	page = re.search(r"<dc:identifier[^>]*>(https://standardebooks\.org/ebooks/[^<]+)</dc:identifier>", opf)
	page_url = page.group(1) if page else f"https://standardebooks.org/ebooks/{'/'.join(repo.split('_'))}"
	return Book(
		title=title, author=author, description=description,
		cover_url=f"{page_url}/downloads/cover-thumbnail.jpg",
		chapters=shape([Chapter(c.title, c.paragraphs) for c in chapters]),
		language="en",
	)
