"""MCP server for projects and forms (streamable HTTP at /mcp).

Clients sign in with the same Auth0 tenant and API as the REST API; the server
advertises Auth0 through OAuth protected-resource metadata. Tools call the REST
route handlers directly, so roles and visibility rules are exactly the REST ones.
"""

import contextlib
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

import anyio
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations

from infrastructure.config import get_settings
from api.forms import dependencies as form_handlers
from api.forms import router
from api.forms.schemas.create import FormCreate
from api.forms.schemas.patch import FormPatch
from application.forms.commands.submit_form.request import SubmitForm
from application.forms.queries.get_form.request import GetForm
from application.forms.queries.get_submission.request import GetSubmission
from domain.forms.interface import FormNotFound
from domain.forms.validation import FormValidationError
from api.projects import router as projects
from api.projects.dependencies import RoleContext, role_context
from domain.projects.aggregate import ADMIN, EDITOR, VIEWER
from api.projects.schemas import MemberWrite, ProjectCreate, ProjectPatch
from application.projects.system import get_projects_app
from infrastructure.auth0.tokens import Auth0Error, Principal, verify_token

READ = ToolAnnotations(readOnlyHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True)


class Auth0TokenVerifier(TokenVerifier):
    """Auth0 access token -> AccessToken, provisioning the profile like the REST API does."""

    async def verify_token(self, token: str) -> AccessToken | None:
        return await anyio.to_thread.run_sync(self._verify, token)

    def _verify(self, token: str) -> AccessToken | None:
        settings = get_settings()
        try:
            base = verify_token(token, settings)
        except Auth0Error:
            return None
        from application.accounts import ProvisioningError, get_accounts_app

        try:
            doc = get_accounts_app().provision(
                sub=base.sub, email=base.email, email_verified=base.email_verified
            )
        except ProvisioningError:
            return None
        return AccessToken(
            token=token,
            client_id=str(base.raw.get("azp") or base.raw.get("client_id") or ""),
            scopes=str(base.raw.get("scope") or "").split(),
            expires_at=base.raw.get("exp"),
            subject=base.sub,
            claims={
                "iss": base.raw.get("iss"),
                "email": base.email,
                "email_verified": base.email_verified,
                "is_admin": bool(doc.get("is_admin")),
                "username": doc.get("username", ""),
            },
        )


def _principal() -> Principal:
    tok = get_access_token()
    if tok is None or not tok.subject:
        raise ToolError("Not authenticated")
    claims = tok.claims or {}
    return Principal(
        sub=tok.subject,
        email=claims.get("email", ""),
        email_verified=bool(claims.get("email_verified")),
        raw=claims,
        is_admin=bool(claims.get("is_admin")),
        username=claims.get("username", ""),
    )


def _call(fn, *args, **kwargs) -> Any:
    """Run a REST handler and turn its HTTP errors into tool errors."""
    try:
        return jsonable_encoder(fn(*args, **kwargs))
    except HTTPException as exc:
        raise ToolError(f"{exc.status_code}: {exc.detail}") from exc


def _ctx(project_id: str, minimum: str) -> RoleContext:
    try:
        return role_context(UUID(project_id), _principal(), minimum)
    except ValueError as exc:
        raise ToolError("project_id must be a UUID") from exc
    except HTTPException as exc:
        raise ToolError(f"{exc.status_code}: {exc.detail}") from exc


def _uuid(value: str, name: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise ToolError(f"{name} must be a UUID") from exc


def _resource_url() -> str:
    return get_settings().mcp_resource_url or "http://localhost:8000/mcp"


def build_mcp(token_verifier: TokenVerifier | None = None) -> MCPServer:
    settings = get_settings()
    resource_url = _resource_url()
    mcp = MCPServer(
        name="drexapi",
        title="drexapi projects and forms",
        instructions=(
            "Manage drexapi projects (members and roles) and their forms. Roles: viewer < editor < admin. "
            "Viewers read, editors create and edit, project admins manage members and delete. "
            "Every form belongs to a project; deleting the project deletes its forms. "
            "Form fields are objects {name, type, label, required, options}; "
            "type is one of text, textarea, email, number, url, checkbox, select, multiselect, date."
        ),
        version="1.0.0",
        token_verifier=token_verifier or Auth0TokenVerifier(),
        auth=AuthSettings(
            issuer_url=f"https://{settings.auth0_domain or 'auth0.invalid'}/",
            resource_server_url=resource_url,
            # Auth0 binds tokens to the API audience, which verify_token already checks
            validate_token_resource=False,
        ),
    )

    # --- projects ---

    @mcp.tool(annotations=READ)
    def list_projects(limit: int = 50, skip: int = 0) -> list[dict]:
        """Projects you belong to, newest first."""
        return _call(
            projects.list_projects,
            principal=_principal(),
            limit=min(max(limit, 1), 500),
            skip=max(skip, 0),
        )

    @mcp.tool(annotations=READ)
    def get_project(project_id: str) -> dict:
        """One project. Needs viewer."""
        return _call(
            projects.get_project, ctx=_ctx(project_id, VIEWER), app=get_projects_app()
        )

    @mcp.tool(annotations=WRITE)
    def create_project(
        name: str, description: str = "", metadata: dict | None = None
    ) -> dict:
        """Create a project. You become its admin."""
        body = ProjectCreate(
            name=name, description=description, metadata=metadata or {}
        )
        return _call(
            projects.create_project,
            body=body,
            principal=_principal(),
            app=get_projects_app(),
        )

    @mcp.tool(annotations=WRITE)
    def update_project(
        project_id: str,
        name: str | None = None,
        description: str | None = None,
        metadata: dict | None = None,
    ) -> dict:
        """Change a project's name, description or metadata. Needs editor. Omitted fields stay as they are."""
        changes = {
            k: v
            for k, v in {
                "name": name,
                "description": description,
                "metadata": metadata,
            }.items()
            if v is not None
        }
        return _call(
            projects.patch_project,
            body=ProjectPatch(**changes),
            ctx=_ctx(project_id, EDITOR),
            app=get_projects_app(),
        )

    @mcp.tool(annotations=DESTRUCTIVE)
    def delete_project(project_id: str) -> str:
        """Delete a project. Needs project admin. Cannot be undone."""
        _call(projects.delete_project, ctx=_ctx(project_id, ADMIN), app=get_projects_app())
        return "deleted"

    @mcp.tool(annotations=READ)
    def list_members(project_id: str) -> list[dict]:
        """Members and roles of a project. Needs viewer."""
        return _call(projects.list_members, ctx=_ctx(project_id, VIEWER))

    @mcp.tool(annotations=WRITE)
    def set_member(
        project_id: str, user_id: str, role: Literal["viewer", "editor", "admin"]
    ) -> dict:
        """Add a member or change their role. user_id is their Auth0 sub. Needs project admin."""
        return _call(
            projects.add_member,
            body=MemberWrite(user_id=user_id, role=role),
            ctx=_ctx(project_id, ADMIN),
            app=get_projects_app(),
        )

    @mcp.tool(annotations=DESTRUCTIVE)
    def remove_member(project_id: str, user_id: str) -> str:
        """Remove a member. The owner cannot be removed. Needs project admin."""
        _call(
            projects.remove_member,
            user_id=user_id,
            ctx=_ctx(project_id, ADMIN),
            app=get_projects_app(),
        )
        return "removed"

    # --- forms ---

    @mcp.tool(annotations=READ)
    def list_forms(
        project_id: str | None = None, limit: int = 50, skip: int = 0
    ) -> list[dict]:
        """Forms in one project, or (without project_id) forms across all your projects."""
        pid = _uuid(project_id, "project_id") if project_id else None
        return _call(
            router.list_forms,
            principal=_principal(),
            project_id=pid,
            limit=min(max(limit, 1), 500),
            skip=max(skip, 0),
        )

    @mcp.tool(annotations=READ)
    def get_form(form_id: str) -> dict:
        """A form's definition (fields, version, visibility)."""
        return _call(
            router.get_form, fid=_uuid(form_id, "form_id"), principal=_principal()
        )

    @mcp.tool(annotations=WRITE)
    def create_form(
        project_id: str,
        name: str,
        fields: list[dict],
        slug: str | None = None,
        description: str = "",
        is_public: bool = False,
        notify_emails: list[str] | None = None,
    ) -> dict:
        """Create a form in a project (every form belongs to one). Needs editor.
        is_public lets anyone submit without signing in."""
        try:
            body = FormCreate.model_validate(
                {
                    "name": name,
                    "slug": slug,
                    "project_id": project_id,
                    "description": description,
                    "schema": fields,
                    "is_public": is_public,
                    "notify_emails": notify_emails or [],
                }
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        return _call(router.create_form, body=body, principal=_principal())

    @mcp.tool(annotations=WRITE)
    def update_form(
        form_id: str,
        name: str | None = None,
        description: str | None = None,
        fields: list[dict] | None = None,
        is_public: bool | None = None,
        notify_emails: list[str] | None = None,
        is_active: bool | None = None,
    ) -> dict:
        """Change a form. Changing fields bumps its version. is_active=false stops submissions. Needs editor."""
        patch = {
            k: v
            for k, v in {
                "name": name,
                "description": description,
                "schema": fields,
                "is_public": is_public,
                "notify_emails": notify_emails,
                "is_active": is_active,
            }.items()
            if v is not None
        }
        return _call(
            router.patch_form,
            fid=_uuid(form_id, "form_id"),
            body=FormPatch.model_validate(patch),
            principal=_principal(),
        )

    @mcp.tool(annotations=READ)
    def list_submissions(form_id: str, limit: int = 100, skip: int = 0) -> list[dict]:
        """Submissions to a form, newest first."""
        return _call(
            router.list_submissions,
            fid=_uuid(form_id, "form_id"),
            principal=_principal(),
            limit=min(max(limit, 1), 1000),
            skip=max(skip, 0),
        )

    @mcp.tool(annotations=WRITE)
    def submit_form(form_id: str, data: dict) -> dict:
        """Submit an entry as yourself. data maps field names to values."""
        fid = _uuid(form_id, "form_id")
        principal = _principal()
        doc = form_handlers.get_form()(GetForm(fid))
        if not doc or not doc["is_active"]:
            raise ToolError("404: Form not found")
        try:
            sid = form_handlers.submit_form()(
                SubmitForm(fid, data=data, submitter=principal.sub, user_agent="mcp")
            )
        except FormValidationError as exc:
            raise ToolError(f"400: {exc.detail}") from exc
        except FormNotFound as exc:
            raise ToolError("404: Form not found") from exc
        return jsonable_encoder(
            form_handlers.get_submission()(GetSubmission(fid, sid)) or {"id": str(sid)}
        )

    return mcp


def http_app(server: MCPServer):
    """Streamable HTTP app. DNS-rebinding protection accepts the public host from
    MCP_RESOURCE_URL plus localhost; without this, a deployed server answers 421."""
    public = urlsplit(_resource_url())
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[public.netloc, "127.0.0.1:*", "localhost:*", "[::1]:*"],
            allowed_origins=[
                f"{public.scheme}://{public.netloc}",
                "http://127.0.0.1:*",
                "http://localhost:*",
            ],
        ),
    )


mcp = build_mcp()
# mounted at the root after every REST route: serves /mcp and /.well-known/oauth-protected-resource
mcp_app = http_app(mcp)


@contextlib.asynccontextmanager
async def lifespan(_app):
    async with mcp.session_manager.run():
        yield
