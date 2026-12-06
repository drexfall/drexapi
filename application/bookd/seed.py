"""Import books into Mongo from the list in data/bookd/catalog.csv.

    python -m application.bookd.seed                     # everything not yet imported, in list order
    python -m application.bookd.seed dracula emma        # just these slugs (re-imported if present)
    python -m application.bookd.seed --limit 200         # the next 200
    python -m application.bookd.seed --source wikisource --language bn
    python -m application.bookd.seed --force             # re-import books already stored

Safe to stop and run again: books already stored are skipped, and books that failed before are
skipped unless --retry. Build the list with `python -m application.bookd.catalog_build`.

Where the text goes: with the R2_* settings, each chapter's text is uploaded to R2
(books/<slug>/<idx>.json.gz) and Mongo keeps only book metadata and chapter titles. Without
them, the text is stored zlib-packed in Mongo.

Storage budget, not a book count: the run stops when the Mongo cluster's data and indexes reach
80% of its quota (--quota-mb, or BOOKD_MONGO_QUOTA_MB; default 512, Atlas's free tier, counted
across every database on the cluster). The other 20% is headroom for readers' data and for
noticing that storage is running out before it does. The guard measures Mongo only: with R2 on,
that is just book metadata (about 2 KB a book) and R2 usage isn't limited here. Without R2 it
counts the text too.
"""

import argparse
import csv
import os
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from domain.bookd import languages
from infrastructure.bookd import aozora, gutenberg, standard_ebooks, wikisource
from infrastructure.bookd.media import r2_configured
from infrastructure.bookd.sources import load_narration
from infrastructure.bookd.text import Book
from infrastructure.persistence.bookd import get_catalog_store, mongo_configured

DATA = Path(__file__).resolve().parents[2] / "data" / "bookd"
CSV_PATH = DATA / "catalog.csv"
FAILED_PATH = DATA / "seed_failed.csv"
# Atlas's free tier. The seed fills BUDGET_SHARE of it and leaves the rest as headroom.
DEFAULT_QUOTA_MB = 512
BUDGET_SHARE = 0.8


@dataclass(frozen=True)
class Entry:
	# standardebooks/<repo> on GitHub
	repo: str
	slug: str
	year: int
	genres: tuple[str, ...]
	featured: bool = False
	# title to look up on LibriVox, if it differs
	librivox_title: str | None = None


# The first catalog, hand-picked: catalog_build keeps their slugs, years, genres and featured flags.
LEGACY: list[Entry] = [
	Entry("jane-austen_pride-and-prejudice", "pride-and-prejudice", 1813, ("Romance", "Classics"), featured=True),
	Entry("herman-melville_moby-dick", "moby-dick", 1851, ("Adventure", "Classics")),
	Entry("lewis-carroll_alices-adventures-in-wonderland_john-tenniel", "alice-in-wonderland", 1865, ("Fantasy", "Classics"), librivox_title="Alice's Adventures in Wonderland"),
	Entry("mary-shelley_frankenstein", "frankenstein", 1818, ("Horror", "Science Fiction", "Classics"), featured=True),
	Entry("arthur-conan-doyle_the-adventures-of-sherlock-holmes", "adventures-of-sherlock-holmes", 1892, ("Mystery",), featured=True),
	Entry("bram-stoker_dracula", "dracula", 1897, ("Horror", "Classics"), featured=True),
	Entry("f-scott-fitzgerald_the-great-gatsby", "the-great-gatsby", 1925, ("Classics", "Romance"), featured=True),
	Entry("oscar-wilde_the-picture-of-dorian-gray", "the-picture-of-dorian-gray", 1890, ("Horror", "Classics")),
	Entry("h-g-wells_the-war-of-the-worlds", "the-war-of-the-worlds", 1898, ("Science Fiction",), featured=True),
	Entry("h-g-wells_the-time-machine", "the-time-machine", 1895, ("Science Fiction",)),
	Entry("robert-louis-stevenson_treasure-island", "treasure-island", 1883, ("Adventure",)),
	Entry("charlotte-bronte_jane-eyre", "jane-eyre", 1847, ("Romance", "Classics")),
	Entry("jonathan-swift_gullivers-travels", "gullivers-travels", 1726, ("Satire", "Adventure", "Fantasy")),
	# Agatha Christie died in 1976: catalog_build leaves this out (public domain in India from 2037).
	Entry("agatha-christie_the-mysterious-affair-at-styles", "the-mysterious-affair-at-styles", 1920, ("Mystery",)),
	Entry("l-frank-baum_the-wonderful-wizard-of-oz", "the-wonderful-wizard-of-oz", 1900, ("Fantasy", "Adventure")),
	Entry("arthur-conan-doyle_the-hound-of-the-baskervilles", "the-hound-of-the-baskervilles", 1902, ("Mystery", "Horror")),
	Entry("edgar-rice-burroughs_a-princess-of-mars", "a-princess-of-mars", 1912, ("Science Fiction", "Adventure")),
	Entry("mark-twain_the-adventures-of-huckleberry-finn", "huckleberry-finn", 1884, ("Adventure", "Satire", "Classics"), librivox_title="Adventures of Huckleberry Finn"),
	Entry("jane-austen_emma", "emma", 1815, ("Romance", "Satire")),
	Entry("robert-louis-stevenson_the-strange-case-of-dr-jekyll-and-mr-hyde", "jekyll-and-hyde", 1886, ("Horror", "Mystery")),
]
# Older code imported CATALOG.
CATALOG = LEGACY


def read_list() -> list[dict]:
	with CSV_PATH.open(encoding="utf-8", newline="") as f:
		rows = list(csv.DictReader(f))
	return sorted(rows, key=lambda r: int(r["priority"] or 10**9))


def _legacy_rows() -> list[dict]:
	"""The hand-picked twenty, for a checkout that has no catalog.csv yet."""
	return [{
		"priority": str(i), "slug": e.slug, "source": "standardebooks", "ref": e.repo, "language": "en",
		"title": "", "author": "", "author_death": "", "year": str(e.year), "genres": "|".join(e.genres),
		"featured": "1" if e.featured else "", "librivox_title": e.librivox_title or "",
	} for i, e in enumerate(LEGACY)]


def load(row: dict) -> Book:
	source, ref = row["source"], row["ref"]
	if source == "standardebooks":
		return standard_ebooks.load(ref)
	if source == "gutenberg":
		return gutenberg.load(int(ref), title=row["title"], author=row["author"], lang=row["language"])
	if source == "wikisource":
		lang, _, title = ref.partition(":")
		return wikisource.load(lang, title, author_hint=row["author"])
	if source == "aozora":
		return aozora.load(ref, title=row["title"], author=row["author"])
	raise ValueError(f"unknown source {source!r}")


def _int(s: str | None) -> int | None:
	try:
		return int(s or "")
	except ValueError:
		return None


def seed_one(row: dict) -> str:
	book = load(row)
	if not book.chapters:
		raise RuntimeError("no chapters parsed")
	lang = row["language"] or book.language
	tracks = []
	# LibriVox is almost all English and European languages; skip the lookup where it has nothing.
	if lang not in languages.INDIAN and lang not in ("zh", "ja"):
		tracks = load_narration(book.title, book.author, row.get("librivox_title") or None,
								language=languages.name(lang))

	store = get_catalog_store()
	# Chapters first: a reader never sees a book doc pointing at missing chapters.
	store.replace_chapters(row["slug"], [
		{"idx": i, "title": c.title, "paragraphs": c.paragraphs, "words": c.words}
		for i, c in enumerate(book.chapters)
	])
	store.upsert_book({
		"slug": row["slug"],
		"title": book.title or row["title"],
		"author": book.author or row["author"] or "Anonymous",
		"description": book.description,
		"cover_url": book.cover_url,
		"year": _int(row.get("year")) or book.year,
		"genres": [g for g in row.get("genres", "").split("|") if g] or ["Classics"],
		"featured": row.get("featured") == "1",
		"language": lang,
		"source": f"{row['source']}:{row['ref']}",
		"author_death": _int(row.get("author_death")),
		"chapters": [{"idx": i, "title": c.title, "words": c.words} for i, c in enumerate(book.chapters)],
		"chapter_count": len(book.chapters),
		"words": book.words,
		"tracks": [{"idx": t.idx, "title": t.title, "url": t.url, "duration_sec": t.duration_sec} for t in tracks],
		"has_narration": bool(tracks),
		"updated_at": datetime.now(timezone.utc).isoformat(),
	})
	return f"{book.title} by {book.author}: {len(book.chapters)} chapters, {book.words:,} words, {len(tracks)} tracks"


def _failed_path(source: str | None) -> Path:
	# One file per --source, so imports of different sources can run side by side.
	return FAILED_PATH.with_name(f"seed_failed-{source}.csv") if source else FAILED_PATH


def _read_failed() -> dict[str, str]:
	out: dict[str, str] = {}
	for path in sorted(DATA.glob("seed_failed*.csv")):
		with path.open(encoding="utf-8", newline="") as f:
			out.update({r["slug"]: r["error"] for r in csv.DictReader(f)})
	return out


def _write_failed(failed: dict[str, str], path: Path = FAILED_PATH) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	with path.open("w", encoding="utf-8", newline="") as f:
		w = csv.writer(f)
		w.writerow(["slug", "error"])
		for slug, err in sorted(failed.items()):
			w.writerow([slug, err[:300]])


def main(argv: list[str]) -> int:
	ap = argparse.ArgumentParser(prog="python -m application.bookd.seed", description=__doc__,
								 formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument("slugs", nargs="*", help="import just these (re-imports them if stored)")
	ap.add_argument("--limit", type=int, default=0, help="import at most this many")
	ap.add_argument("--source", help="only this source: standardebooks, wikisource, gutenberg, aozora")
	ap.add_argument("--language", help="only this language code, e.g. bn")
	ap.add_argument("--force", action="store_true", help="re-import books already stored")
	ap.add_argument("--retry", action="store_true", help="try books that failed before again")
	ap.add_argument("--refresh-metadata", action="store_true",
					help="update stored books' genres, year, featured flag and author dates from the list; fetch no text")
	ap.add_argument("--workers", type=int, default=4)
	ap.add_argument("--quota-mb", type=int, default=int(os.environ.get("BOOKD_MONGO_QUOTA_MB", DEFAULT_QUOTA_MB)),
					help=f"the Mongo cluster's storage quota; the import stops at {BUDGET_SHARE * 100:.0f}%% of it")
	args = ap.parse_args(argv)

	if not mongo_configured():
		print("MONGODB_URI is not set: an in-memory catalog would vanish when this command exits.")
		return 2
	have_list = CSV_PATH.exists()
	rows = read_list() if have_list else _legacy_rows()
	if not have_list:
		print("No data/bookd/catalog.csv: importing the original twenty. "
			  "Run `python -m application.bookd.catalog_build` for the full list.")

	store = get_catalog_store()
	stored = store.sources()
	if args.refresh_metadata:
		n = 0
		for r in rows:
			if r["slug"] in stored and (not args.source or r["source"] == args.source):
				fields = {"genres": [g for g in r.get("genres", "").split("|") if g] or ["Classics"],
						  "featured": r.get("featured") == "1", "author_death": _int(r.get("author_death"))}
				if _int(r.get("year")):
					fields["year"] = _int(r.get("year"))
				n += store.update_book(r["slug"], fields)
		print(f"Updated metadata of {n} stored books.")
		return 0
	failed = _read_failed()
	only = set(args.slugs)
	todo = [
		r for r in rows
		if (not only or r["slug"] in only)
		and (not args.source or r["source"] == args.source)
		and (not args.language or r["language"] == args.language)
		and (only or args.force or r["slug"] not in stored)
		and (only or args.retry or r["slug"] not in failed)
	]
	if args.limit:
		todo = todo[:args.limit]
	budget_mb = args.quota_mb * BUDGET_SHARE
	budget = budget_mb * 2**20
	used = store.storage_bytes()
	print("Chapter text → R2; Mongo holds metadata only." if r2_configured()
		  else "R2 isn't configured: chapter text → Mongo (zlib-packed).")
	print(f"{len(todo)} to import ({len(stored)} stored, {len(failed)} failed before). "
		  f"Cluster data {used / 2**20:.0f} MB of a {budget_mb:.0f} MB budget "
		  f"({BUDGET_SHARE:.0%} of {args.quota_mb} MB).", flush=True)
	if used >= budget:
		print("Already over budget: nothing imported.")
		return 1

	out_path = _failed_path(args.source)
	# The failures this run owns: its source's (or every source's without --source).
	source_of = {r["slug"]: r["source"] for r in rows}

	def mine() -> dict[str, str]:
		return {k: v for k, v in failed.items() if not args.source or source_of.get(k) == args.source}

	done = 0
	lock = threading.Lock()
	stop = threading.Event()
	started = time.monotonic()

	def run(row: dict) -> None:
		nonlocal done
		if stop.is_set():
			return
		try:
			msg = seed_one(row)
			with lock:
				done += 1
				failed.pop(row["slug"], None)
				print(f"  ✓ [{row['language']}] {row['slug']}: {msg}", flush=True)
		except Exception as exc:  # keep going; report at the end
			with lock:
				failed[row["slug"]] = f"{type(exc).__name__}: {exc}"
				print(f"  ✗ [{row['language']}] {row['slug']}: {exc}", flush=True)

	pending: set = set()
	queue = iter(todo)
	with ThreadPoolExecutor(max_workers=args.workers) as pool:
		since_check = 0
		while True:
			while not stop.is_set() and len(pending) < args.workers * 2:
				row = next(queue, None)
				if row is None:
					break
				pending.add(pool.submit(run, row))
			if not pending:
				break
			finished, pending = wait(pending, return_when=FIRST_COMPLETED)
			since_check += len(finished)
			if since_check >= 10:
				since_check = 0
				used = store.storage_bytes()
				with lock:
					_write_failed(mine(), out_path)
					rate = done / max(1.0, time.monotonic() - started) * 3600
					print(f"  … {done} imported, {used / 2**20:.0f} MB used, ~{rate:.0f} books/hour", flush=True)
				if used >= budget:
					print(f"Storage budget reached ({used / 2**20:.0f} MB ≥ {budget_mb:.0f} MB, "
						  f"{BUDGET_SHARE:.0%} of {args.quota_mb} MB): stopping. On a bigger cluster, set "
						  "BOOKD_MONGO_QUOTA_MB (or --quota-mb) to its size to carry on.", flush=True)
					stop.set()
	_write_failed(mine(), out_path)
	used = store.storage_bytes()
	print(f"Imported {done}/{len(todo)}. Cluster data {used / 2**20:.0f} MB. "
		  f"{len(mine())} failed (listed in data/bookd/{out_path.name}; --retry to try again).")
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
