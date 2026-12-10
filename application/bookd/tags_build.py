"""Give every book tags: its genres, then what Project Gutenberg's catalog says it is about.

    python -m application.bookd.tags_build --dry-run       # show what each book would get
    python -m application.bookd.tags_build                 # every book an admin hasn't retagged
    python -m application.bookd.tags_build dracula emma    # just these

Gutenberg's catalog (data/bookd/cache/pg_catalog.csv.gz, fetched by the Gutenberg importer) lists
Library of Congress subjects ("Vampires -- Fiction", "Epistolary fiction") and bookshelves
("Gothic Fiction") for each of its books. Books from other sources are matched to a Gutenberg
edition by title and author, as a Goodreads import is. Tags an admin edited are left alone.
"""

import argparse
import csv
import gzip
import io
import re
import sys

from application.bookd.goodreads import CatalogIndex
from application.bookd.visibility import MAX_TAGS, clean_tags
from infrastructure.bookd.gutenberg import CACHE
from infrastructure.persistence.bookd import get_catalog_store

# Enough to find a book by; admins may give up to MAX_TAGS.
TAGS_PER_BOOK = 10

# Subject phrases that name a kind of book, as the tag they become.
KINDS = {
    "science fiction": "Science Fiction",
    "detective and mystery stories": "Detective",
    "love stories": "Romance",
    "adventure stories": "Adventure",
    "ghost stories": "Ghosts",
    "horror tales": "Horror",
    "fairy tales": "Fairy Tales",
    "fables": "Fables",
    "short stories": "Short Stories",
    "historical fiction": "Historical",
    "war stories": "War",
    "sea stories": "Sea",
    "humorous stories": "Humour",
    "psychological fiction": "Psychological",
    "epistolary fiction": "Epistolary",
    "gothic fiction": "Gothic",
    "domestic fiction": "Domestic",
    "bildungsromans": "Coming of Age",
    "satire": "Satire",
    "allegories": "Allegory",
    "utopias": "Utopia",
    "dystopias": "Dystopia",
    "fantasy fiction": "Fantasy",
    "fantasy literature": "Fantasy",
    "children's stories": "Children's",
    "picaresque literature": "Picaresque",
    "political fiction": "Political",
    "western stories": "Western",
    "spy stories": "Spies",
    "legends": "Legends",
    "mythology": "Mythology",
    "epic poetry": "Epic Poetry",
    "tragedies": "Tragedy",
    "comedies": "Comedy",
}
# Heads too broad to help anyone find a book.
VAGUE = {
    "fiction", "english fiction", "american fiction", "literature", "english literature", "poetry",
    "english poetry", "american poetry", "drama", "english drama", "stories", "novels", "text",
    "readers", "short stories", "man-woman relationships", "young women", "young men", "women",
    "men", "families", "friendship", "love", "children", "boys", "girls", "life", "conduct of life",
}
# Bookshelves are mostly lists ("Best Books Ever", "Movie Books"); only these say what a book is.
SHELVES = {
    "gothic fiction": "Gothic", "horror": "Horror", "science fiction": "Science Fiction",
    "fantasy": "Fantasy", "adventure": "Adventure", "detective fiction": "Detective",
    "crime fiction": "Crime", "mystery fiction": "Mystery", "humor": "Humour", "mythology": "Mythology",
    "philosophy": "Philosophy", "travel": "Travel", "western": "Western", "spirituality": "Spirituality",
    "historical fiction": "Historical", "children's literature": "Children's", "fairy tales": "Fairy Tales",
}


def _head(subject: str) -> str | None:
    """"Vampires -- Fiction" -> "Vampires"; "Holmes, Sherlock (Fictitious character) -- Fiction"
    -> "Sherlock Holmes"; "London (England) -- Fiction" -> "London"."""
    head = subject.split(" -- ")[0].strip().rstrip(".")
    character = "(Fictitious character)" in head
    head = re.sub(r"\s*\([^)]*\)", "", head).strip()
    if character and "," in head:
        last, first = [x.strip() for x in head.split(",", 1)]
        head = f"{first} {last}"
    if "," in head or len(head) > 30 or len(head) < 3 or head.lower() in VAGUE:
        return None
    return head[:1].upper() + head[1:]


def subject_tags(subjects: str, shelves: str) -> list[str]:
    kinds, about, shelf = [], [], []
    for s in (x.strip() for x in subjects.split(";")):
        if not s:
            continue
        low = s.lower()
        kind = next((t for k, t in KINDS.items() if low.startswith(k)), None)
        if kind:
            kinds.append(kind)
        elif low.endswith("-- fiction") or low.endswith("-- juvenile fiction"):
            if (h := _head(s)):
                about.append(h)
    for s in (x.strip() for x in shelves.split(";")):
        name = re.sub(r"^(browsing|category):\s*", "", s, flags=re.I).strip().lower()
        if name in SHELVES:
            shelf.append(SHELVES[name])
    return kinds + about + shelf


def load_gutenberg() -> tuple[dict[str, dict], CatalogIndex]:
    rows: dict[str, dict] = {}
    path = CACHE / "pg_catalog.csv.gz"
    with gzip.open(path, "rb") as f:
        for r in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")):
            if r.get("Type") != "Text":
                continue
            # "Stoker, Bram, 1847-1912" -> "Bram Stoker" for the matcher
            first = (r.get("Authors") or "").split(";")[0]
            parts = [p.strip() for p in first.split(",") if p.strip() and not re.search(r"\d", p)]
            author = " ".join(reversed(parts[:2])) if parts else ""
            rows[r["Text#"]] = {"slug": r["Text#"], "title": r["Title"].split("\n")[0], "author": author,
                                "language": r.get("Language") or "en", "subjects": r.get("Subjects") or "",
                                "shelves": r.get("Bookshelves") or ""}
    return rows, CatalogIndex(list(rows.values()))


def tags_for(book: dict, pg: dict[str, dict], index: CatalogIndex) -> list[str]:
    row = pg.get(str(book.get("ref"))) if book.get("source") == "gutenberg" else None
    if row is None:
        row = index.find(book["title"], book.get("author", ""))
    found = subject_tags(row["subjects"], row["shelves"]) if row else []
    return clean_tags([*book.get("genres", []), *found])[:TAGS_PER_BOOK]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m application.bookd.tags_build", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slugs", nargs="*", help="only these books")
    ap.add_argument("--dry-run", action="store_true", help="print the tags; change nothing")
    args = ap.parse_args(argv)

    if not (CACHE / "pg_catalog.csv.gz").exists():
        print("No Gutenberg catalog in data/bookd/cache: run the Gutenberg importer once to fetch it.")
        return 2
    pg, index = load_gutenberg()
    store = get_catalog_store()
    books = store.books()
    if args.slugs:
        books = [b for b in books if b["slug"] in set(args.slugs)]
    changed = kept = 0
    for b in books:
        if b.get("tags_edited"):
            kept += 1
            continue
        tags = tags_for(b, pg, index)
        if tags == b.get("tags"):
            continue
        changed += 1
        if args.dry_run:
            print(f"  {b['slug']}: {', '.join(tags)}")
        else:
            store.update_book(b["slug"], {"tags": tags})
    verb = "Would retag" if args.dry_run else "Retagged"
    print(f"{verb} {changed} of {len(books)} book(s); {kept} keep the tags an admin gave them.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
