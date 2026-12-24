"""A member's lists: parts to buy with quantities, priced across the stores. A list is a Bom; the
member who made it is the only one who sees it."""

from infrastructure.persistence.trackistor import get_bom_store

from .pricing import price_bom, price_boms


def _head(doc: dict) -> dict:
	return {
		"id": doc["id"], "name": doc["name"], "description": doc.get("description") or "",
		"createdAt": doc["created_at"], "updatedAt": doc["updated_at"],
	}


def mine(owner: str) -> list[dict]:
	"""Newest change first. `parts` holds the ids on each list, so the app can tell where a part is already."""
	docs = get_bom_store().list_for_owner(owner)
	priced = price_boms([d["items"] for d in docs], None)
	return [
		{**_head(d), "parts": [i["product"] for i in d["items"]], "summary": p["summary"]}
		for d, p in zip(docs, priced)
	]


def detail(doc: dict) -> dict:
	return {**_head(doc), **price_bom(doc["items"], None)}
