"""Ratings and reviews of catalog books.

A member has at most one review per book: a rating from 0 to 100 (%), some text, or both. They
may also rate the book on each of its tags ("Horror 90%, Gothic 70%"); then the overall rating is
the average of the tag ratings, rounded. Reviews are
not Reader events (like reading progress): they are public content kept in their own store,
and a Goodreads import can write hundreds at once.

Each review carries a snapshot of who wrote it (`reviewer`: display name, username, picture),
refreshed on every review they save. The member's Auth0 `sub` never leaves drexapi: reviews are
told apart by `id` and the viewer's own is flagged `mine`.
"""

import re
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

MAX_TEXT = 10_000

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ReviewInvalid(ValueError):
    """Neither a rating nor any text, a rating outside 0-100, or a tag the book doesn't have."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def review_id(sub: str, book: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"/bookd/reviews/{sub}/{book}"))


def clean_text(text: str) -> str:
    """Plain text: no control characters, no trailing spaces, at most one blank line in a row."""
    text = _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()[:MAX_TEXT]


def tag_ratings(given: list[dict] | None, book_tags: list[str]) -> list[dict]:
    """[{tag, rating}] in the book's own spelling and order; raises on a tag it doesn't have."""
    if not given:
        return []
    known = {t.lower(): t for t in book_tags}
    out: dict[str, int] = {}
    for g in given:
        name = known.get(str(g.get("tag", "")).strip().lower())
        if name is None:
            raise ReviewInvalid(f"This book isn't tagged {g.get('tag')!r}.")
        r = g.get("rating")
        if not isinstance(r, int) or not 0 <= r <= 100:
            raise ReviewInvalid("Ratings go from 0% to 100%.")
        out[name] = r
    return [{"tag": t, "rating": out[t]} for t in book_tags if t in out]


def make_doc(
    *,
    sub: str,
    book: str,
    rating: int | None,
    text: str,
    spoiler: bool,
    reviewer: dict,
    tags: list[dict] | None = None,
    book_tags: list[str] | None = None,
    existing: dict | None = None,
    source: str = "bookd",
    at: str | None = None,
) -> dict:
    """A review ready to store. `at` dates an imported review (when it was read on Goodreads).
    With tag ratings the overall rating is their average, whatever `rating` says."""
    text = clean_text(text or "")
    by_tag = tag_ratings(tags, book_tags or [])
    if by_tag:
        rating = round(sum(t["rating"] for t in by_tag) / len(by_tag))
    if rating is not None and not 0 <= rating <= 100:
        raise ReviewInvalid("Ratings go from 0% to 100%.")
    if rating is None and not text:
        raise ReviewInvalid("Rate the book or write a few words about it.")
    stamp = at or _now()
    return {
        "id": review_id(sub, book),
        "sub": sub,
        "book": book,
        "rating": rating,
        "tags": by_tag,
        "text": text,
        "spoiler": bool(spoiler and text),
        "source": source,
        "created_at": existing["created_at"] if existing and not at else stamp,
        "updated_at": stamp,
        "reviewer": reviewer,
    }


def public(doc: dict, viewer_sub: str | None) -> dict:
    """A review as anyone may see it."""
    reviewer = doc.get("reviewer") or {}
    return {
        "id": doc.get("id") or review_id(doc["sub"], doc["book"]),
        "rating": doc.get("rating"),
        "tags": doc.get("tags") or [],
        "text": doc.get("text", ""),
        "spoiler": bool(doc.get("spoiler")),
        "source": doc.get("source", "bookd"),
        "created_at": doc["created_at"],
        "updated_at": doc["updated_at"],
        "reviewer": {
            "name": reviewer.get("name") or "Reader",
            "username": reviewer.get("username"),
            "avatar_url": reviewer.get("avatar_url"),
        },
        "mine": viewer_sub is not None and doc["sub"] == viewer_sub,
    }
