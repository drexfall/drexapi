"""Smoke test for project-scoped form access. In-memory stores, fake principals.

Run: .venv/bin/python scripts/smoke_forms_access.py
"""
import os

# process env beats .env: never touch a live event store or cluster
os.environ.update(PERSISTENCE_MODULE="eventsourcing.sqlite", SQLITE_DBNAME=":memory:", MONGODB_URI="")

from fastapi.testclient import TestClient  # noqa: E402

from es.domain import EDITOR, VIEWER  # noqa: E402
from es.forms.readmodel import (  # noqa: E402
	InMemoryFormStore,
	InMemorySubmissionStore,
	set_form_store,
	set_submission_store,
)
from es.readmodel import InMemoryReadModelStore, set_read_store  # noqa: E402
from es.system import get_projects_app  # noqa: E402
from fastapp.auth import Principal, require_principal  # noqa: E402
from fastapp.main import app  # noqa: E402

FIELD = [{"name": "email", "type": "email", "label": "Email", "required": True}]


def main() -> None:
	set_read_store(InMemoryReadModelStore())
	set_form_store(InMemoryFormStore())
	set_submission_store(InMemorySubmissionStore())

	who = {"sub": "auth0|owner"}
	app.dependency_overrides[require_principal] = lambda: Principal(
		sub=who["sub"], email="", email_verified=True, raw={}
	)
	c = TestClient(app)

	def as_(sub):
		who["sub"] = sub
		return c

	projects = get_projects_app()
	puuid = projects.create(owner_id="auth0|owner", name="Forms Access")
	pid = str(puuid)
	projects.add_member(puuid, "auth0|editor", EDITOR)
	projects.add_member(puuid, "auth0|viewer", VIEWER)

	# create: editor yes, viewer 403, outsider 404 (project hidden)
	r = as_("auth0|editor").post("/forms", json={"name": "Signup", "project_id": pid, "schema": FIELD})
	assert r.status_code == 201, r.text
	fid = r.json()["id"]
	assert as_("auth0|viewer").post("/forms", json={"name": "X", "project_id": pid}).status_code == 403
	assert as_("auth0|stranger").post("/forms", json={"name": "X", "project_id": pid}).status_code == 404

	# read: every member, including the owner who did not create it
	for sub in ("auth0|owner", "auth0|editor", "auth0|viewer"):
		assert as_(sub).get(f"/forms/{fid}").status_code == 200, sub
		assert as_(sub).get(f"/forms/{fid}/submissions").status_code == 200, sub
	assert as_("auth0|stranger").get(f"/forms/{fid}").status_code == 404

	# write: editor+ only
	assert as_("auth0|viewer").patch(f"/forms/{fid}", json={"name": "Nope"}).status_code == 403
	assert as_("auth0|owner").patch(f"/forms/{fid}", json={"name": "Renamed"}).json()["name"] == "Renamed"

	# listing: project forms show for members, personal forms stay with their owner
	personal = as_("auth0|viewer").post("/forms", json={"name": "Mine"}).json()["id"]
	ids = {f["id"] for f in as_("auth0|viewer").get("/forms").json()}
	assert ids == {fid, personal}, ids
	ids = {f["id"] for f in as_("auth0|editor").get("/forms").json()}
	assert ids == {fid}, ids
	assert [f["id"] for f in as_("auth0|editor").get(f"/forms?project_id={pid}").json()] == [fid]
	assert as_("auth0|stranger").get(f"/forms?project_id={pid}").status_code == 404
	assert as_("auth0|editor").get(f"/forms/{personal}").status_code == 404

	# removed member loses access, even to a form they created
	projects.remove_member(puuid, "auth0|editor")
	assert as_("auth0|editor").get(f"/forms/{fid}").status_code == 404

	print("OK — project-scoped form access")


if __name__ == "__main__":
	main()
