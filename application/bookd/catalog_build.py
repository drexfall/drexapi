"""Find public-domain books and write the import list, data/bookd/catalog.csv.

    python -m application.bookd.catalog_build                 # every source (about 20 minutes)
    python -m application.bookd.catalog_build wikisource      # just one; other sources' rows are kept

Sources: Standard Ebooks (English), Wikisource (Indian languages), Project Gutenberg (European
languages and Chinese), Aozora Bunko (Japanese). Every book on the list is public domain in India:
its author and translator died 61 or more years ago (wikidata.public_domain_in_india), or the text
is classical. There is no limit on how many books a source or language contributes: the list holds
every eligible book, and the seed's storage budget decides how far an import gets. So the list is
ordered for a cut-off: whatever made it in is a balanced shelf, because lanes per language take
turns (English and Indian languages more often than the rest) and each lane runs best-first.
`python -m application.bookd.seed` imports it in that order.
"""

import csv
import hashlib
import re
import sys
from pathlib import Path

from application.bookd.seed import LEGACY
from infrastructure.bookd import aozora, gutenberg, standard_ebooks, wikisource
from infrastructure.bookd.text import slugify

CSV_PATH = Path(__file__).resolve().parents[2] / "data" / "bookd" / "catalog.csv"
FIELDS = ["priority", "slug", "source", "ref", "language", "title", "author", "author_death", "year",
		  "genres", "featured", "librivox_title"]

WIKISOURCE_LANGS = ["hi", "bn", "ta", "te", "mr", "ml", "kn", "gu", "pa", "as", "ur", "sa"]
# Gutenberg languages, every eligible book, most downloaded first. English comes after Standard
# Ebooks' editions (better typeset, with covers) and skips the titles they have.
GUTENBERG_LANGS = ["fr", "de", "fi", "nl", "it", "es", "pt", "hu", "sv", "zh", "el", "la", "da", "ca", "eo",
				   "pl", "no", "tl", "cy", "af", "en"]
# How often each lane gets a turn in the import order.
WEIGHT = {"en": 4, "indian": 2, "world": 1}
INDIAN = {"hi", "bn", "ta", "te", "mr", "ml", "kn", "gu", "pa", "or", "as", "ur", "sa", "pi"}


def _hash_slug(lang: str, key: str) -> str:
	return f"{lang}-{hashlib.sha1(key.encode()).hexdigest()[:10]}"


def _latin_slug(title: str, author: str, fallback: str) -> str:
	"""A readable slug for Latin-script titles; a stable hash for others."""
	s = slugify(title)
	ascii_share = sum(ch.isascii() for ch in title) / max(1, len(title))
	return s if s and ascii_share > 0.8 else fallback


def rows_standard_ebooks() -> list[dict]:
	legacy = {e.repo: e for e in LEGACY}
	rows = []
	for f in standard_ebooks.discover():
		e = legacy.get(f.repo)
		rows.append({
			"slug": e.slug if e else _latin_slug(f.title, f.author, f"se-{f.repo}"),
			"source": "standardebooks", "ref": f.repo, "language": "en",
			"title": f.title, "author": f.author, "author_death": f.author_death or "",
			"year": (e.year if e else f.year) or "",
			"genres": "|".join(e.genres if e else f.genres),
			"featured": "1" if e and e.featured else "",
			"librivox_title": (e.librivox_title if e else None) or "",
			"_lane": "en", "_rank": (0 if e else 1, f.words),
		})
	return rows


def rows_wikisource() -> list[dict]:
	rows = []
	for lang in WIKISOURCE_LANGS:
		try:
			found = wikisource.discover(lang)
		except Exception as exc:
			print(f"  {lang}: discovery failed: {exc}")
			continue
		# Authors with more works on the wiki first, taking turns so no one author fills the lane.
		by_author: dict[str, list] = {}
		for f in found:
			by_author.setdefault(f.author, []).append(f)
		authors = sorted(by_author, key=lambda a: -len(by_author[a]))
		turn = 0
		while any(by_author.values()):
			for a in authors:
				if by_author[a]:
					f = by_author[a].pop(0)
					rows.append({
						"slug": _hash_slug(lang, f.title), "source": "wikisource", "ref": f"{lang}:{f.title}",
						"language": lang, "title": f.title, "author": f.author,
						"author_death": f.author_death if f.author_death is not None else "",
						"year": "", "genres": "Classics", "featured": "", "librivox_title": "",
						"_lane": lang, "_rank": (turn,),
					})
			turn += 1
	return rows


def rows_gutenberg() -> list[dict]:
	rows = []
	for f in gutenberg.discover(GUTENBERG_LANGS):
		rows.append({
			"slug": _latin_slug(f.title, f.author, f"pg-{f.id}"), "source": "gutenberg", "ref": str(f.id),
			"language": f.lang, "title": f.title, "author": f.author,
			"author_death": f.author_death if f.author_death is not None else "",
			"year": "", "genres": "|".join(f.genres), "featured": "", "librivox_title": "",
			"_lane": "en-pg" if f.lang == "en" else f.lang, "_rank": (f.rank if f.rank is not None else 10**6, f.id),
		})
	return rows


def rows_aozora() -> list[dict]:
	return [{
		"slug": f"ja-aozora-{f.work_id}", "source": "aozora", "ref": f.url, "language": "ja",
		"title": f.title, "author": f.author, "author_death": f.author_death if f.author_death is not None else "",
		"year": "", "genres": "|".join(f.genres), "featured": "", "librivox_title": "",
		"_lane": "ja", "_rank": (f.rank if f.rank is not None else 10**6, f.work_id),
	} for f in aozora.discover()]


BUILDERS = {
	"standardebooks": rows_standard_ebooks,
	"wikisource": rows_wikisource,
	"gutenberg": rows_gutenberg,
	"aozora": rows_aozora,
}


def order(rows: list[dict]) -> list[dict]:
	"""Weighted round-robin over language lanes; each lane in its own best-first order."""
	lanes: dict[str, list[dict]] = {}
	for r in rows:
		lanes.setdefault(r["_lane"], []).append(r)
	for lane in lanes.values():
		lane.sort(key=lambda r: r["_rank"])
	weight = {k: WEIGHT["en"] if k == "en" else WEIGHT["indian"] if k in INDIAN else 2 if k == "en-pg" else WEIGHT["world"]
			  for k in lanes}
	out: list[dict] = []
	while any(lanes.values()):
		for k in sorted(lanes, key=lambda k: (-weight[k], k)):
			for _ in range(weight[k]):
				if lanes[k]:
					out.append(lanes[k].pop(0))
	return out


def read_csv() -> list[dict]:
	if not CSV_PATH.exists():
		return []
	with CSV_PATH.open(encoding="utf-8", newline="") as f:
		return list(csv.DictReader(f))


def main(argv: list[str]) -> int:
	wanted = argv or list(BUILDERS)
	unknown = [w for w in wanted if w not in BUILDERS]
	if unknown:
		print(f"Unknown source(s): {', '.join(unknown)}. Choose from {', '.join(BUILDERS)}.")
		return 2

	rows: list[dict] = []
	previous = read_csv()
	# A book keeps its slug from one build to the next: progress and Libraries point at it.
	prev_slug = {(r["source"], r["ref"]): r["slug"] for r in previous}
	# Keep the previous list's rows for sources not rebuilt this time.
	for r in previous:
		if r["source"] not in wanted:
			r["_lane"] = "en-pg" if (r["language"], r["source"]) == ("en", "gutenberg") else r["language"]
			r["_rank"] = (int(r["priority"] or 10**9),)
			rows.append(r)
	for name in wanted:
		print(f"→ {name}")
		try:
			rows += BUILDERS[name]()
		except Exception as exc:  # one source down shouldn't lose the others
			print(f"  ✗ {name}: {exc}")

	# Gutenberg's English titles that Standard Ebooks also has: keep only the Standard Ebooks edition.
	def work_key(r: dict) -> str:
		title = re.sub(r"[^a-z0-9]+", " ", re.split(r"[:;]| or,", r["title"].lower())[0]).strip()
		surname = (r["author"].split(" & ")[0].split() or [""])[-1].lower()
		return f"{title}|{surname}"
	se_keys = {work_key(r) for r in rows if r["source"] == "standardebooks"}
	before = len(rows)
	rows = [r for r in rows if not (r["source"] == "gutenberg" and r["language"] == "en" and work_key(r) in se_keys)]
	if before != len(rows):
		print(f"  {before - len(rows)} Gutenberg English titles already in Standard Ebooks: skipped")

	ordered = order(rows)
	for r in ordered:
		r["slug"] = prev_slug.get((r["source"], r["ref"]), r["slug"])
	seen: set[str] = set(prev_slug.get((r["source"], r["ref"])) for r in ordered) - {None}
	unique = []
	for r in ordered:
		if prev_slug.get((r["source"], r["ref"])) == r["slug"]:
			unique.append(r)
			continue
		slug = r["slug"]
		n = 2
		while slug in seen:
			slug = f"{r['slug']}-{n}"
			n += 1
		r["slug"] = slug
		seen.add(slug)
		unique.append(r)

	CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
	with CSV_PATH.open("w", encoding="utf-8", newline="") as f:
		w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
		w.writeheader()
		for i, r in enumerate(unique):
			w.writerow({**r, "priority": i})
	by_lang: dict[str, int] = {}
	for r in unique:
		by_lang[r["language"]] = by_lang.get(r["language"], 0) + 1
	print(f"Wrote {len(unique)} books to {CSV_PATH}")
	print("  " + ", ".join(f"{k} {v}" for k, v in sorted(by_lang.items(), key=lambda kv: -kv[1])))
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
