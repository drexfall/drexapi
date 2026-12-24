import csv
import io
from urllib.parse import quote

from fastapi import Response

from application.trackistor.pricing import site_names


def _text(value: str | None) -> str:
	"""Spreadsheets run a cell that starts like a formula, and part names come from the stores."""
	value = value or ""
	return f"'{value}" if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def bom_csv(name: str, lines: list[dict]) -> Response:
	stores = site_names()
	buf = io.StringIO()
	w = csv.writer(buf, quoting=csv.QUOTE_ALL)
	w.writerow(["Part", "Qty", "Note", "Best store", "Unit price (INR)", "Line total (INR)", "Link"])
	for line in lines:
		best = line["best"] or {}
		w.writerow([
			_text((line["product"] or {}).get("name")), line["qty"], _text(line["note"]),
			stores.get(best.get("site"), ""), best.get("price", ""),
			line["lineTotal"] if line["lineTotal"] is not None else "", _text(best.get("url")),
		])
	ascii_name = "".join(c if c.isascii() and (c.isalnum() or c in "._-") else "_" for c in name)
	return Response(
		buf.getvalue(), media_type="text/csv; charset=utf-8",
		headers={"content-disposition": f"attachment; filename=\"{ascii_name}.csv\"; filename*=UTF-8''{quote(name, safe='')}.csv"},
	)
