"""A member's year in review: the books they read in a calendar year, from their reading progress,
reviews and Library.

Progress keeps only where a member last was in each book and when, so a book counts in the year it
was last read in, and words read are estimated from how far through each book they got.
"""

from collections import Counter

from application.bookd import queries
from domain.bookd import languages
from infrastructure.persistence.bookd import get_progress_store, get_review_store

YEAR_BOOKS = 24
TOP = 3


def year_in_review(sub: str, reader: dict, year: int) -> dict:
	y = f"{year:04d}"
	by_slug = queries._books_by_slug()
	read = []
	for p in get_progress_store().recent(sub, 10_000):
		if not p.get("updated_at", "").startswith(y):
			continue
		b = by_slug.get(p["book"])
		if not b or (b.get("disabled") and not queries.keeps(reader, b)):
			continue
		count = b.get("chapter_count", 0)
		finished = count > 0 and p["chapter_idx"] >= count - 1
		share = 1.0 if finished else (p["chapter_idx"] / count if count else 0.0)
		read.append((b, p, finished, int((b.get("words") or 0) * share)))

	genres: Counter = Counter()
	authors: Counter = Counter()
	langs: Counter = Counter()
	for b, _, _, _ in read:
		genres.update(b.get("genres", []))
		authors[b["author"]] += 1
		langs[b.get("language") or "en"] += 1

	written = [d for d in get_review_store().by_sub(sub, 0, 10_000) if d.get("created_at", "").startswith(y)]
	ratings = [d["rating"] for d in written if d.get("rating") is not None]
	# Finished books first, then the furthest along.
	read.sort(key=lambda r: (not r[2], -r[1]["chapter_idx"]))
	return {
		"year": year,
		"books_read": len(read),
		"books_finished": sum(1 for r in read if r[2]),
		"words_read": sum(r[3] for r in read),
		"reviews_written": len(written),
		"average_rating": round(sum(ratings) / len(ratings), 1) if ratings else None,
		"library_added": sum(1 for i in reader.get("my_list", []) if i.get("added_at", "").startswith(y)),
		"top_genres": [{"name": g, "n": n} for g, n in genres.most_common(TOP)],
		"top_authors": [{"name": a, "n": n} for a, n in authors.most_common(TOP)],
		"languages": [
			{"code": c, "name": languages.LANGUAGES.get(c, (c, c))[0], "n": n} for c, n in langs.most_common()
		],
		"books": [
			{**queries.card(b), "progress": queries.progress_doc(p, b.get("chapter_count", 0))}
			for b, p, _, _ in read[:YEAR_BOOKS]
		],
	}
