"""What Trackistor's admins did, and when: the admin panel's Log.

Entries go in drexapi's audit store (accounts.get_audit_store) with actions named "trackistor.<what>",
so drexapi's own admins see them too. A failed entry never undoes or blocks what the admin did.
"""

import logging
from datetime import datetime, timezone

from infrastructure.persistence.accounts import get_audit_store
from infrastructure.persistence.trackistor import get_admin_log_store, get_member_store

PREFIX = "trackistor."
PAGE_SIZE = 50

log = logging.getLogger(__name__)


def record(actor: str, action: str, target_type: str = "", target_id: str = "", label: str = "") -> None:
	"""`label` names the target as it was then, e.g. an offer's title."""
	try:
		get_audit_store().append({
			"action": f"{PREFIX}{action}", "actor": actor,
			"target_type": target_type, "target_id": target_id, "metadata": {"label": label},
			"created_at": datetime.now(timezone.utc).isoformat(),
		})
	except Exception:
		log.exception("admin log: couldn't record %s on %s %s", action, target_type, target_id)


def page(page: int) -> dict:
	rows, total = get_admin_log_store().page(PREFIX, (page - 1) * PAGE_SIZE, PAGE_SIZE)
	names = get_member_store().names({r["actor"] for r in rows})
	return {
		"items": [
			{
				"at": r["created_at"], "action": r["action"].removeprefix(PREFIX), "by": names.get(r["actor"]),
				"label": (r.get("metadata") or {}).get("label") or "",
			}
			for r in rows
		],
		"total": total, "page": page, "pageSize": PAGE_SIZE,
	}
