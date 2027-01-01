"""What bookd's admins did, and when: the admin panel's Log.

Entries go in drexapi's audit store (accounts.get_audit_store) with actions named "bookd.<what>", so
drexapi's own admins see them too. A failed entry never undoes or blocks what the admin did.
"""

import logging
from datetime import datetime, timezone

from application.bookd import social
from infrastructure.persistence.accounts import get_audit_store

PREFIX = "bookd."

log = logging.getLogger(__name__)


def record(actor: str, action: str, target_type: str, target_id: str, label: str = "", **detail) -> None:
	"""`label` names the target as it was then: a book's title, a member's username."""
	try:
		get_audit_store().append({
			"action": f"{PREFIX}{action}",
			"actor": actor,
			"target_type": target_type,
			"target_id": target_id,
			"metadata": {"label": label, **detail},
			"created_at": datetime.now(timezone.utc).isoformat(),
		})
	except Exception:
		log.exception("admin log: couldn't record %s on %s %s", action, target_type, target_id)


def page(offset: int, limit: int) -> dict:
	rows, total = get_audit_store().list_prefix(PREFIX, limit, offset)
	people = {sub: social.person(sub) for sub in {r["actor"] for r in rows}}
	return {
		"total": total,
		"entries": [
			{
				"at": r["created_at"],
				"action": r["action"].removeprefix(PREFIX),
				"by": people[r["actor"]]["name"],
				"target_type": r["target_type"],
				"target": r["target_id"],
				"label": (r.get("metadata") or {}).get("label") or "",
				"detail": str((r.get("metadata") or {}).get("detail") or ""),
			}
			for r in rows
		],
		"next_offset": offset + limit if offset + limit < total else None,
	}
