"""A member's own reading in figures, for Account, Activity: what's in their Library, how far they are in
the books they've started, the genres they keep and how they rate.

Progress keeps only where a member last was in each book, so a book counts as finished once they've
reached its last chapter (as the year in review counts it).
"""

from collections import Counter
from datetime import datetime, timezone

from application.bookd import queries
from infrastructure.persistence.bookd import get_progress_store, get_review_store

MONTHS = 12
GENRES = 8
BOOKS = 100


def _months(now: datetime) -> list[str]:
	"""The last MONTHS months, this one last: "2026-12"."""
	n = now.year * 12 + now.month - 1
	return [f"{m // 12:04d}-{m % 12 + 1:02d}" for m in range(n - MONTHS + 1, n + 1)]


def _added(reader: dict, months: list[str]) -> list[dict]:
	"""Books added each month. `adds` has the ones taken out since; `my_list` the ones from before it was kept."""
	by_month = {m: set((reader.get("adds") or {}).get(m, [])) for m in months}
	for i in reader.get("my_list") or []:
		month = (i.get("added_at") or "")[:7]
		if month in by_month:
			by_month[month].add(i["book"])
	return [{"month": m, "books": len(by_month[m])} for m in months]


def _ratings(sub: str) -> dict:
	"""The member's own ratings, 0-100, in ten bands, as a book's summary has them."""
	docs = get_review_store().by_sub(sub, 0, 10_000)
	given = [d["rating"] for d in docs if d.get("rating") is not None]
	histogram = [0] * 10
	for r in given:
		histogram[min(9, r // 10)] += 1
	return {
		"count": len(given),
		"average": round(sum(given) / len(given), 1) if given else None,
		"histogram": histogram,
		"reviews": sum(1 for d in docs if d.get("text")),
	}


def reading(sub: str, reader: dict) -> dict:
	by_slug = queries._books_by_slug()
	open_book = lambda slug: (b := by_slug.get(slug)) and (not b.get("disabled") or queries.keeps(reader, b)) and b
	started = []
	for p in get_progress_store().recent(sub, 10_000):
		b = open_book(p["book"])
		if not b:
			continue
		count = b.get("chapter_count", 0)
		started.append({
			**queries.card(b),
			"progress": queries.progress_doc(p, count),
			"finished": count > 0 and p["chapter_idx"] >= count - 1,
		})
	library = [b for i in reader.get("my_list") or [] if (b := open_book(i["book"]))]
	genres = Counter(g for b in library for g in b.get("genres", []))
	finished = sum(1 for b in started if b["finished"])
	return {
		"library": len(library),
		"reading": len(started) - finished,
		"finished": finished,
		"months": _added(reader, _months(datetime.now(timezone.utc))),
		"genres": [{"name": g, "books": n} for g, n in genres.most_common(GENRES)],
		"ratings": _ratings(sub),
		"books": started[:BOOKS],
	}
