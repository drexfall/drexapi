"""Authors' birth and death years from Wikidata, for the public-domain check."""

from datetime import date

from infrastructure.bookd import http

API = "https://www.wikidata.org/w/api.php"

Years = tuple[int | None, int | None]


def _year(entity: dict, prop: str) -> int | None:
	years = []
	for claim in entity.get("claims", {}).get(prop, []):
		value = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
		t = value.get("time") if isinstance(value, dict) else None
		if t:
			try:
				years.append(int(t[: t.index("-", 1)]))  # "+1936-00-00T…", "-0500-…"
			except ValueError:
				pass
	# Several claims (disputed dates): take the latest death; the earliest birth or publication.
	if not years:
		return None
	return max(years) if prop == "P570" else min(years)


def _entities(**params) -> dict:
	return http.get_json(API, params={"action": "wbgetentities", "format": "json", "props": "claims|sitelinks", **params}).get("entities", {})


def life_years(qids: list[str]) -> dict[str, Years]:
	"""{qid: (birth year, death year)}; BCE years are negative."""
	out: dict[str, Years] = {}
	uniq = sorted(set(q for q in qids if q))
	for i in range(0, len(uniq), 50):
		for qid, e in _entities(ids="|".join(uniq[i:i + 50])).items():
			if "missing" not in e:
				out[qid] = (_year(e, "P569"), _year(e, "P570"))
	return out


def by_wikipedia(titles: list[str], site: str = "enwiki") -> dict[str, dict]:
	"""{article title: {"born", "died", "published"}} for what those Wikipedia articles are about."""
	out: dict[str, dict] = {}
	uniq = sorted(set(t for t in titles if t))
	for i in range(0, len(uniq), 50):
		ents = _entities(sites=site, titles="|".join(uniq[i:i + 50]))
		for e in ents.values():
			if "missing" in e:
				continue
			title = e.get("sitelinks", {}).get(site, {}).get("title")
			if title:
				out[title] = {"born": _year(e, "P569"), "died": _year(e, "P570"), "published": _year(e, "P577")}
	return out


# India: a work is free from 1 January after 60 years from the author's death (Copyright Act s.22).
# In 2026 that is anyone who died in 1965 or earlier.
LAST_FREE_DEATH_YEAR = date.today().year - 61
# No recorded death but born this long ago: certainly dead before the cut-off.
ANCIENT_BIRTH_YEAR = 1850


def public_domain_in_india(years: Years | None) -> bool:
	if not years:
		return False
	born, died = years
	if died is not None:
		return died <= LAST_FREE_DEATH_YEAR
	return born is not None and born <= ANCIENT_BIRTH_YEAR
