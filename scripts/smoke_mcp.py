"""Smoke test for the MCP server (projects + forms) over streamable HTTP.

A fake token verifier stands in for Auth0: the bearer token is the user's sub.
Run: PYTHONPATH=. .venv/bin/python scripts/smoke_mcp.py
"""
import json
import os

os.environ.update(PERSISTENCE_MODULE="eventsourcing.sqlite", SQLITE_DBNAME=":memory:", MONGODB_URI="")

from fastapi.testclient import TestClient  # noqa: E402
from mcp.server.auth.provider import AccessToken  # noqa: E402

from es.forms.readmodel import (  # noqa: E402
	InMemoryFormStore,
	InMemorySubmissionStore,
	set_form_store,
	set_submission_store,
)
from es.readmodel import InMemoryReadModelStore, set_read_store  # noqa: E402
from fastapp.mcp_server import build_mcp, http_app  # noqa: E402


class FakeVerifier:
	async def verify_token(self, token: str) -> AccessToken | None:
		if not token.startswith("auth0|"):
			return None
		return AccessToken(token=token, client_id="smoke", scopes=[], subject=token,
						   claims={"email": f"{token[6:]}@x.test", "email_verified": True})


def main() -> None:
	set_read_store(InMemoryReadModelStore())
	set_form_store(InMemoryFormStore())
	set_submission_store(InMemorySubmissionStore())
	server = build_mcp(token_verifier=FakeVerifier())
	app = http_app(server)

	with TestClient(app, base_url="http://localhost:8000") as c:
		ids = iter(range(1, 1000))

		def rpc(sub, method, params=None):
			r = c.post("/mcp", headers={
				"authorization": f"Bearer {sub}", "accept": "application/json, text/event-stream",
				"mcp-protocol-version": "2025-06-18",
			}, json={"jsonrpc": "2.0", "id": next(ids), "method": method, "params": params or {}})
			return r

		def call(sub, tool, **args):
			r = rpc(sub, "tools/call", {"name": tool, "arguments": args})
			assert r.status_code == 200, r.text
			res = r.json()["result"]
			text = res["content"][0]["text"] if res.get("content") else ""
			if res.get("isError"):
				return {"error": text}
			return res.get("structuredContent", {}).get("result", res.get("structuredContent")) or json.loads(text)

		# unauthenticated -> 401 with a pointer to the OAuth metadata
		r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 0, "method": "tools/list"})
		assert r.status_code == 401 and "resource_metadata" in r.headers.get("www-authenticate", ""), r.headers
		meta = c.get("/.well-known/oauth-protected-resource/mcp").json()
		assert c.post("/mcp", headers={"host": "evil.example", "authorization": "Bearer auth0|x"}, json={}).status_code == 421
		assert meta["authorization_servers"], meta

		init = rpc("auth0|owner", "initialize", {
			"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "0"},
		})
		assert init.status_code == 200, init.text
		names = {t["name"] for t in rpc("auth0|owner", "tools/list").json()["result"]["tools"]}
		assert {"create_project", "set_member", "create_form", "list_submissions", "submit_form"} <= names, names

		p = call("auth0|owner", "create_project", name="MCP Project")
		pid = p["id"]
		assert [x["id"] for x in call("auth0|owner", "list_projects")] == [pid]
		call("auth0|owner", "set_member", project_id=pid, user_id="auth0|ed", role="editor")
		call("auth0|owner", "set_member", project_id=pid, user_id="auth0|vi", role="viewer")
		assert len(call("auth0|vi", "list_members", project_id=pid)) == 3
		assert "403" in call("auth0|vi", "update_project", project_id=pid, name="Nope")["error"]
		assert call("auth0|ed", "update_project", project_id=pid, name="Renamed")["name"] == "Renamed"
		assert "403" in call("auth0|stranger", "get_project", project_id=pid)["error"]

		fields = [{"name": "email", "type": "email", "label": "Email", "required": True}]
		f = call("auth0|ed", "create_form", name="Signup", project_id=pid, fields=fields)
		assert f.get("id"), f
		assert "403" in call("auth0|vi", "create_form", name="X", project_id=pid, fields=[])["error"]
		assert [x["id"] for x in call("auth0|vi", "list_forms", project_id=pid)] == [f["id"]]
		assert "400" in call("auth0|vi", "submit_form", form_id=f["id"], data={})["error"], "required field"
		s = call("auth0|vi", "submit_form", form_id=f["id"], data={"email": "a@b.co"})
		assert s["data"] == {"email": "a@b.co"} and s["submitter"] == "auth0|vi", s
		assert len(call("auth0|vi", "list_submissions", form_id=f["id"])) == 1
		assert call("auth0|owner", "update_form", form_id=f["id"], is_active=False)["is_active"] is False
		assert "404" in call("auth0|vi", "submit_form", form_id=f["id"], data={"email": "a@b.co"})["error"]
		assert "404" in call("auth0|stranger", "get_form", form_id=f["id"])["error"]

		assert call("auth0|owner", "remove_member", project_id=pid, user_id="auth0|ed") == "removed"
		assert "400" in call("auth0|owner", "remove_member", project_id=pid, user_id="auth0|owner")["error"]
		assert "403" in call("auth0|vi", "delete_project", project_id=pid)["error"]
		assert call("auth0|owner", "delete_project", project_id=pid) == "deleted"

	print("OK — MCP projects + forms tools")


if __name__ == "__main__":
	main()
