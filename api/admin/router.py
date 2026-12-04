"""Platform-admin endpoints (replaces administration app). Gated by require_admin."""

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status

from application.accounts import get_accounts_app
from infrastructure.auth0.management import Auth0MgmtError, delete_user
from infrastructure.persistence.accounts import get_audit_store, get_profile_store
from infrastructure.forms.persistence.stores import get_form_store, get_submission_store
from application.projects.service import CommandError, ProjectNotFound
from infrastructure.persistence.projects import get_read_store as get_projects_store
from application.projects.system import get_projects_app
from api.deps import Principal, require_admin
from api.admin.schemas import AdminUserPatch, RoleAssign

router = APIRouter(prefix="/admin", tags=["admin"])
log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@router.get("/stats")
def stats(principal: Principal = Depends(require_admin)):
    memberships = sum(
        len(p.get("members", [])) for p in get_projects_store().all(10_000, 0)
    )
    return {
        "users": get_profile_store().count(),
        "projects": get_projects_store().count(),
        "memberships": memberships,
        "forms": get_form_store().count(),
        "submissions": get_submission_store().count(),
    }


@router.post("/roles/assign")
def assign_role(body: RoleAssign, principal: Principal = Depends(require_admin)):
    project_id, role = str(body.project_id), body.role.value
    try:
        get_projects_app().add_member(body.project_id, body.user_id, role)
    except ProjectNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    except CommandError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    get_audit_store().append(
        {
            "action": "admin.role_assigned",
            "actor": principal.sub,
            "target_type": "membership",
            "target_id": f"{project_id}:{body.user_id}",
            "metadata": {
                "user_id": body.user_id,
                "project_id": project_id,
                "role": role,
            },
            "created_at": _now(),
        }
    )
    return {"user_id": body.user_id, "project_id": project_id, "role": role}


@router.get("/users")
def list_users(
    principal: Principal = Depends(require_admin),
    limit: int = Query(100, ge=1, le=1000),
    skip: int = Query(0, ge=0),
):
    return get_profile_store().list_all(limit, skip)


@router.get("/users/{username}")
def get_user(username: str, principal: Principal = Depends(require_admin)):
    doc = get_profile_store().get_by_username(username)
    if not doc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return doc


@router.patch("/users/{username}")
def patch_user(
    username: str, body: AdminUserPatch, principal: Principal = Depends(require_admin)
):
    doc = get_profile_store().get_by_username(username)
    if not doc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    app = get_accounts_app()
    changes = body.model_dump(exclude_unset=True)
    if "is_admin" in changes:
        app.set_admin(doc["sub"], changes.pop("is_admin"))
    if changes:
        app.update_profile(doc["sub"], changes)
    return get_profile_store().get_by_username(username)


@router.delete("/users/{username}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_endpoint(username: str, principal: Principal = Depends(require_admin)):
    doc = get_profile_store().get_by_username(username)
    if not doc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    try:
        delete_user(doc["sub"])
    except Auth0MgmtError:
        log.exception("admin delete of %s failed", doc["sub"])
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Auth0 refused the delete; see server logs.")
    get_accounts_app().delete(doc["sub"])
    get_audit_store().append(
        {
            "action": "user.deleted",
            "actor": principal.sub,
            "target_type": "user",
            "target_id": doc["sub"],
            "metadata": {"sub": doc["sub"]},
            "created_at": _now(),
        }
    )


@router.get("/memberships")
def list_memberships(
    principal: Principal = Depends(require_admin),
    limit: int = Query(500, ge=1, le=2000),
    skip: int = Query(0, ge=0),
):
    out = []
    for p in get_projects_store().all(10_000, 0):
        for m in p.get("members", []):
            out.append(
                {
                    "project_id": p["id"],
                    "project_name": p["name"],
                    "user_id": m["user_id"],
                    "role": m["role"],
                }
            )
    return out[skip : skip + limit]


@router.get("/audit")
def list_audit(
    principal: Principal = Depends(require_admin),
    limit: int = Query(200, ge=1, le=1000),
    skip: int = Query(0, ge=0),
):
    return get_audit_store().list(limit, skip)
