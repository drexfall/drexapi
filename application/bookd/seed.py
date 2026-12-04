"""Fills the bookd catalog with public-domain books (needs MONGODB_URI).

	python -m application.bookd.seed               all books (about 2 minutes)
	python -m application.bookd.seed dracula emma  only these slugs

Re-running replaces each book's chapters and tracks, keyed by slug, and resets
cover and audio URLs to their sources: run media_sync again afterwards.
"""
import sys
from dataclasses import dataclass
from datetime import datetime, timezone

from infrastructure.bookd.sources import load_book, load_narration
from infrastructure.persistence.bookd import get_catalog_store, mongo_configured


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


CATALOG: list[Entry] = [
	Entry("jane-austen_pride-and-prejudice", "pride-and-prejudice", 1813, ("Romance", "Classics"), featured=True),
	Entry("herman-melville_moby-dick", "moby-dick", 1851, ("Adventure", "Classics")),
	Entry("lewis-carroll_alices-adventures-in-wonderland", "alice-in-wonderland", 1865, ("Fantasy", "Classics"), librivox_title="Alice's Adventures in Wonderland"),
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
	Entry("agatha-christie_the-mysterious-affair-at-styles", "the-mysterious-affair-at-styles", 1920, ("Mystery",)),
	Entry("l-frank-baum_the-wonderful-wizard-of-oz", "the-wonderful-wizard-of-oz", 1900, ("Fantasy", "Adventure")),
	Entry("arthur-conan-doyle_the-hound-of-the-baskervilles", "the-hound-of-the-baskervilles", 1902, ("Mystery", "Horror")),
	Entry("edgar-rice-burroughs_a-princess-of-mars", "a-princess-of-mars", 1912, ("Science Fiction", "Adventure")),
	Entry("mark-twain_the-adventures-of-huckleberry-finn", "huckleberry-finn", 1884, ("Adventure", "Satire", "Classics"), librivox_title="Adventures of Huckleberry Finn"),
	Entry("jane-austen_emma", "emma", 1815, ("Romance", "Satire")),
	Entry("robert-louis-stevenson_the-strange-case-of-dr-jekyll-and-mr-hyde", "jekyll-and-hyde", 1886, ("Horror", "Mystery")),
]


def seed_one(entry: Entry) -> None:
	print(f"→ {entry.slug}")
	book = load_book(entry.repo, entry.slug)
	if not book.chapters:
		raise RuntimeError(f"{entry.slug}: no chapters parsed")
	tracks = load_narration(book.title, book.author, entry.librivox_title)

	store = get_catalog_store()
	# Chapters first: a reader never sees a book doc pointing at missing chapters.
	store.replace_chapters(entry.slug, [
		{"idx": i, "title": c.title, "paragraphs": c.paragraphs, "words": c.words}
		for i, c in enumerate(book.chapters)
	])
	store.upsert_book({
		"slug": entry.slug,
		"title": book.title,
		"author": book.author,
		"description": book.description,
		"cover_url": book.cover_url,
		"year": entry.year,
		"genres": list(entry.genres),
		"featured": entry.featured,
		"source": f"standardebooks:{entry.repo}",
		"chapters": [{"idx": i, "title": c.title, "words": c.words} for i, c in enumerate(book.chapters)],
		"chapter_count": len(book.chapters),
		"tracks": [{"idx": t.idx, "title": t.title, "url": t.url, "duration_sec": t.duration_sec} for t in tracks],
		"has_narration": bool(tracks),
		"updated_at": datetime.now(timezone.utc).isoformat(),
	})
	print(f"  {book.title} by {book.author}: {len(book.chapters)} chapters, {len(tracks)} narration tracks")


def main(argv: list[str]) -> int:
	if not mongo_configured():
		print("MONGODB_URI is not set: an in-memory catalog would vanish when this command exits.")
		return 2
	only = set(argv)
	entries = [e for e in CATALOG if e.slug in only] if only else CATALOG
	failures: list[str] = []
	for entry in entries:
		try:
			seed_one(entry)
		except Exception as exc:  # keep going; report at the end
			failures.append(entry.slug)
			print(f"  ✗ {entry.slug}: {exc}")
	print(f"Seeded {len(entries) - len(failures)}/{len(entries)} books.")
	if failures:
		print(f"Failed: {', '.join(failures)}")
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
