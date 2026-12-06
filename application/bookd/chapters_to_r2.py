"""Move chapter text that is still in Mongo to R2.

    python -m application.bookd.chapters_to_r2 --dry-run    # what would move, and how much
    python -m application.bookd.chapters_to_r2              # every book with text in Mongo
    python -m application.bookd.chapters_to_r2 dracula emma # just these

Each chapter is uploaded to R2 (books/<slug>/<idx>.json.gz), then its Mongo doc is deleted:
the book doc's chapter list is all Mongo keeps per chapter. A stopped run can simply be started
again. Needs MONGODB_URI and the R2_* settings.
"""

import argparse
import sys
import time

from infrastructure.bookd.media import r2_configured
from infrastructure.persistence.bookd import MongoCatalogStore, get_catalog_store, mongo_configured


def main(argv: list[str]) -> int:
	ap = argparse.ArgumentParser(prog="python -m application.bookd.chapters_to_r2", description=__doc__,
								 formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument("slugs", nargs="*", help="only these books")
	ap.add_argument("--dry-run", action="store_true", help="count what would move; change nothing")
	args = ap.parse_args(argv)

	if not mongo_configured():
		print("MONGODB_URI is not set.")
		return 2
	if not r2_configured() and not args.dry_run:
		print("R2 isn't configured: set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY and R2_BUCKET.")
		return 2
	store = get_catalog_store()
	if not isinstance(store, MongoCatalogStore):
		print("The catalog store isn't Mongo; nothing to move.")
		return 2

	slugs = args.slugs or store.books_with_text_in_mongo()
	print(f"{'Dry run: ' if args.dry_run else ''}{len(slugs)} book(s) with chapter text in Mongo.", flush=True)
	before = store.storage_bytes()
	moved = kept = size = 0
	failures: list[str] = []
	started = time.monotonic()
	for n, slug in enumerate(slugs, 1):
		try:
			m, k, b = store.move_text_to_r2(slug, dry_run=args.dry_run)
		except Exception as exc:  # keep going; the next run retries it
			failures.append(slug)
			print(f"  ✗ [{n}/{len(slugs)}] {slug}: {exc}", flush=True)
			continue
		moved, kept, size = moved + m, kept + k, size + b
		verb = "would move" if args.dry_run else "moved"
		print(f"  ✓ [{n}/{len(slugs)}] {slug}: {verb} {m} chapter(s), {b / 1024:.0f} KB; {k} already in R2", flush=True)

	verb = "Would move" if args.dry_run else "Moved"
	print(f"{verb} {moved} chapter(s), {size / 2**20:.1f} MB of packed text, "
		  f"in {time.monotonic() - started:.0f}s; {kept} were already in R2.")
	if not args.dry_run:
		after = store.storage_bytes()
		print(f"Cluster data: {before / 2**20:.0f} MB before, {after / 2**20:.0f} MB after.")
	if failures:
		print(f"Failed: {', '.join(failures)} (run again to retry).")
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
