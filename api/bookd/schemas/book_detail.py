from typing import Literal

from api.bookd.schemas.book_card import BookCard
from api.bookd.schemas.chapter_summary import ChapterSummary
from api.bookd.schemas.narration import Narration
from api.bookd.schemas.progress import Progress
from api.bookd.schemas.rating_summary import RatingSummary
from api.bookd.schemas.reviewer import Reviewer


class BookDetail(BookCard):
	description: str
	chapters: list[ChapterSummary]
	narration: Narration
	in_my_list: bool
	# the member liked it, and how many have
	liked: bool = False
	likes: int = 0
	# every chapter opens for the member: in their library, theirs, or lent to them (old builds)
	unlocked: bool
	# books adding it uses: 0 when they added it earlier this month or it was bought for them, else 1
	add_cost: Literal[0, 1] = 1
	# someone paid for it in the Marketplace, for this member to keep
	bought: bool = False
	# its author took it out of the catalog, and only whoever bought it can still open it
	kept: bool = False
	# they have to ask before they add it: needed (not asked yet) or pending (asked). off: they can't ask
	# either, so whoever runs their group adds it
	approval: Literal["needed", "pending", "off"] | None = None
	# what it costs in the Marketplace, in paise; null while that's off
	price: int | None = None
	# Duo and Family: the member can share this book with their group (it's in their Library)
	shareable: bool = False
	# they share it
	shared_by_me: bool = False
	# someone in their group shares it with them, so every chapter opens
	shared_by: Reviewer | None = None
	progress: Progress | None
	# star ratings from every reader; absent from older API builds
	rating: RatingSummary | None = None
	# the copyright line of a book published by a bookd author ("© 2026 Pen Name. All rights
	# reserved."); null for the public-domain catalog
	rights: str | None = None
	# a bookd author's username, for their profile; null for the public-domain catalog
	author_username: str | None = None
