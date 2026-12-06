"""Aozora Bunko (Japanese): its index CSV for discovery, each work's XHTML for text.

Aozora marks works whose copyright has expired in Japan; India's rule (60 years from death) is
checked against every author's and translator's death date in the index as well.
"""

import csv
import io
import re
import zipfile
from dataclasses import dataclass

from lxml import html as lhtml

from infrastructure.bookd import http, wikidata
from infrastructure.bookd.text import Book, Chapter, clean, shape, tidy_title

INDEX_URL = "https://www.aozora.gr.jp/index_pages/list_person_all_extended_utf8.zip"
RANKING_URL = "https://www.aozora.gr.jp/access_ranking/2022_xhtml.html"
_TEXT_ROLES = {"著者", "翻訳者", "編者", "校訂者"}
_HEAD = "\uE000H:"  # a private-use mark that never occurs in the text

# NDC (Japanese decimal classification) 9xx literature classes, to bookd genres.
_NDC = [
	(re.compile(r"NDC K?91[34]"), None),  # novels, essays: general fiction
	(re.compile(r"NDC K?911"), "Poetry"),
	(re.compile(r"NDC K?912"), "Drama"),
	(re.compile(r"NDC K?9[0-9]3"), None),
	(re.compile(r"NDC K?388"), "Myths & Folklore"),
]


@dataclass
class Found:
	work_id: int
	title: str
	author: str
	author_death: int | None
	url: str
	genres: list[str]
	rank: int | None


def _year(date: str) -> int | None:
	m = re.match(r"-?\d{1,4}", date or "")
	return int(m.group(0)) if m else None


def discover(log=print) -> list[Found]:
	raw = http.get(INDEX_URL, timeout=300).content
	with zipfile.ZipFile(io.BytesIO(raw)) as z:
		name = next(n for n in z.namelist() if n.endswith(".csv"))
		rows = list(csv.DictReader(io.TextIOWrapper(z.open(name), encoding="utf-8-sig")))
	ranking = http.get_text(RANKING_URL)
	rank_of: dict[int, int] = {}
	for n, wid in enumerate(re.findall(r"/cards/\d+/card(\d+)\.html", ranking)):
		rank_of.setdefault(int(wid), n)

	works: dict[int, list[dict]] = {}
	for r in rows:
		works.setdefault(int(r["作品ID"]), []).append(r)
	found: list[Found] = []
	for wid, people in works.items():
		r = people[0]
		url = r["XHTML/HTMLファイルURL"]
		if r["作品著作権フラグ"] != "なし" or not url.endswith(".html"):
			continue
		creators = [p for p in people if p["役割フラグ"] in _TEXT_ROLES]
		if not creators or not all(
			wikidata.public_domain_in_india((_year(p["生年月日"]), _year(p["没年月日"]))) for p in creators
		):
			continue
		ndc = r["分類番号"]
		if not re.search(r"NDC K?9\d\d|NDC K?388", ndc):  # literature and folklore only
			continue
		genres = [g for rx, g in _NDC if rx.search(ndc) and g] or ["Classics"]
		authors = [p for p in creators if p["役割フラグ"] == "著者"] or creators
		author = "・".join(dict.fromkeys(f"{p['姓']}{p['名']}" for p in authors))
		title = r["作品名"] + (f" {r['副題']}" if r["副題"] else "")
		deaths = [y for p in creators if (y := _year(p["没年月日"])) is not None]
		found.append(Found(wid, title, author, max(deaths) if deaths else None, url, list(dict.fromkeys(genres)),
						   rank_of.get(wid)))
	found.sort(key=lambda f: (f.rank if f.rank is not None else 10**6, f.work_id))
	log(f"  aozora: {len(found)} free in India")
	return found


def load(url: str, *, title: str, author: str) -> Book:
	raw = http.get(url, timeout=120).content
	head = raw[:1024].decode("ascii", errors="ignore").lower()
	# Files are Shift_JIS (labelled "Shift_JIS", "x-sjis" or "sjis"), a few EUC-JP, newer ones UTF-8.
	codec = "euc_jp" if "euc-jp" in head else "shift_jis" if re.search(r"shift_jis|x-sjis|\bsjis", head) else "utf-8"
	markup = raw.decode("cp932" if codec == "shift_jis" else codec, errors="replace")
	root = lhtml.fromstring(markup.encode("utf-8"), parser=lhtml.HTMLParser(encoding="utf-8"))
	found = root.xpath("//div[contains(@class,'main_text')]")
	# Older hand-made pages have no main_text: the body is the text, title first, source notes last.
	main = found[0] if found else root.find(".//body")
	if main is None:
		raise ValueError("no text in the page")
	if not found:
		for el in main.xpath(".//h1 | .//h2 | .//*[contains(@class,'bibliographical_information')]"):
			el.getparent().remove(el)
	# Readings (furigana) would double every word read aloud; keep the base text.
	for el in main.xpath(".//rt | .//rp | .//*[contains(@class,'notes')]"):
		el.getparent().remove(el) if el.getparent() is not None else None
	# Headings become marked lines, so one pass over the text splits chapters.
	for head in main.xpath(".//h3 | .//h4 | .//h5"):
		label = clean(head.text_content()).replace("\n", " ")
		for child in list(head):
			head.remove(child)
		head.text = f"\n{_HEAD}{label}\n"
		head.tail = "\n" + (head.tail or "")
	for br in main.iter("br"):
		br.tail = "\n" + (br.tail or "")
	for div in main.iter("div"):
		div.tail = "\n" + (div.tail or "")

	chapters: list[Chapter] = []
	cur = Chapter(title, [])
	for line in main.text_content().split("\n"):
		# "底本：" opens the source notes (edition, proofreaders) at the end of every Aozora text.
		if re.match(r"\s*底本[:：]", line):
			break
		if line.startswith(_HEAD):
			if cur.paragraphs:
				chapters.append(cur)
			cur = Chapter(tidy_title(line[len(_HEAD):]) or title, [])
			continue
		line = clean(line)
		if line:
			cur.paragraphs.append(line)
	if cur.paragraphs:
		chapters.append(cur)
	return Book(title=title, author=author, description="", cover_url=None, chapters=shape(chapters), language="ja")
