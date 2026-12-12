"""Rewrite members' read docs that still hold a plan id from before plans v2.

    python -m application.bookd.migrate_plans --dry-run    # count what would change
    python -m application.bookd.migrate_plans              # rewrite those docs

Run it once, after the deploy. It's optional: tiers.plan_of already reads old docs right. It
matters for anything that reads `tier` straight from Mongo: Peach becomes Casual, Navy Enthusiast,
the old Gold (₹249) Psychotic and Family Gold Family. Docs written since the deploy carry plan_v 2,
and the filter leaves them alone, so running it twice changes nothing.
"""

import argparse
import sys

from domain.bookd.tiers import LEGACY_V1, TIERS
from infrastructure.persistence.bookd import get_reader_store


def main(argv: list[str]) -> int:
	parser = argparse.ArgumentParser(prog="python -m application.bookd.migrate_plans", description=__doc__.splitlines()[0])
	parser.add_argument("--dry-run", action="store_true", help="count the docs that would change, change nothing")
	args = parser.parse_args(argv)

	store = get_reader_store()
	total = 0
	for legacy, tier in LEGACY_V1.items():
		n = store.count_legacy(legacy) if args.dry_run else store.migrate_legacy(legacy, tier, TIERS[tier].group, tier == "duo")
		if n:
			print(f"  {legacy} -> {tier}: {n}")
		total += n
	verb = "Would rewrite" if args.dry_run else "Rewrote"
	print(f"{verb} {total} member doc(s).")
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
