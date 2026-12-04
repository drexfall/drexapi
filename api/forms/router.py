"""Form definitions + submissions (replaces forms.views.FormDefinitionViewSet).

Every form belongs to a project; access follows the caller's project role."""

import logging
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)

from api.deps import Principal, optional_principal, require_principal
from api.uploads import MB, read_limited
from api.forms import dependencies as handlers
from api.forms.schemas.create import FormCreate
from api.forms.schemas.patch import FormPatch
from api.forms.schemas.write import SubmissionWrite
from application.forms.commands.create_form.request import CreateForm
from application.forms.commands.set_form_active.request import SetFormActive
from application.forms.commands.submit_form.request import SubmitForm
from application.forms.commands.update_form.request import UpdateForm
from application.forms.queries.get_form.request import GetForm
from application.forms.queries.get_submission.request import GetSubmission
from application.forms.queries.list_forms.request import ListForms
from application.forms.queries.list_project_forms.request import ListProjectForms
from application.forms.queries.list_submissions.request import ListSubmissions
from application.projects.service import CommandError, ProjectNotFound
from domain.forms.interface import FormNotFound
from domain.forms.validation import FormValidationError
from domain.projects.aggregate import EDITOR, VIEWER, role_at_least
from infrastructure.carousels.adapters import ImageKitStorage
from infrastructure.config import get_settings
from infrastructure.persistence import projects as readmodel

router = APIRouter(prefix="/forms", tags=["forms"])
log = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
MAX_IMAGE_BYTES = 10 * MB


def _check_project(project_id: str, principal: Principal, minimum: str) -> None:
    """404 unless the caller is a project member (no leaking which projects exist), 403 if the role is too low."""
    if principal.is_admin:
        return
    store = readmodel.get_read_store()
    role = store.get_role(project_id, principal.sub) if store.get(project_id) else None
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    if not role_at_least(role, minimum):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Insufficient role for this project"
        )


def _form_or_404(fid: UUID, principal: Principal, minimum: str = VIEWER) -> dict:
    """Forms follow the caller's role in the owning project."""
    doc = handlers.get_form()(GetForm(fid))
    if not doc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if principal.is_admin:
        return doc
    role = readmodel.get_read_store().get_role(doc["project_id"], principal.sub)
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if not role_at_least(role, minimum):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Insufficient role for this project"
        )
    return doc


@router.get("")
def list_forms(
    principal: Principal = Depends(require_principal),
    project_id: UUID | None = None,
    limit: int = Query(50, ge=1, le=500),
    skip: int = Query(0, ge=0),
):
    if project_id is not None:
        _check_project(str(project_id), principal, VIEWER)
        return handlers.list_project_forms()(ListProjectForms(str(project_id), limit, skip))
    pids = (
        []
        if principal.is_admin
        else readmodel.get_read_store().project_ids_for_member(principal.sub)
    )
    return handlers.list_forms()(ListForms(pids, principal.is_admin, limit, skip))


@router.post("", status_code=status.HTTP_201_CREATED)
def create_form(body: FormCreate, principal: Principal = Depends(require_principal)):
    project_id = str(body.project_id)
    _check_project(project_id, principal, EDITOR)
    try:
        fid = handlers.create_form()(
            CreateForm(
                owner_id=principal.sub,
                name=body.name,
                slug=body.slug,
                project_id=project_id,
                description=body.description,
                schema=body.form_schema,
                is_public=body.is_public,
                notify_emails=body.notify_emails,
            )
        )
    except FormValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.detail)
    except ProjectNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    except CommandError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    return handlers.get_form()(GetForm(fid))


@router.get("/{fid}")
def get_form(fid: UUID, principal: Principal = Depends(require_principal)):
    return _form_or_404(fid, principal)


@router.patch("/{fid}")
def patch_form(
    fid: UUID, body: FormPatch, principal: Principal = Depends(require_principal)
):
    _form_or_404(fid, principal, EDITOR)
    changes = body.model_dump(exclude_unset=True)
    if "form_schema" in changes:
        changes["schema"] = changes.pop("form_schema")
    try:
        if "is_active" in changes:
            handlers.set_form_active()(SetFormActive(fid, changes.pop("is_active")))
        if changes:
            handlers.update_form()(UpdateForm(fid, **changes))
    except FormValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.detail)
    return handlers.get_form()(GetForm(fid))


@router.get("/{fid}/submissions")
def list_submissions(
    fid: UUID,
    principal: Principal = Depends(require_principal),
    limit: int = Query(500, ge=1, le=1000),
    skip: int = Query(0, ge=0),
):
    _form_or_404(fid, principal)
    return handlers.list_submissions()(ListSubmissions(fid, limit, skip))


@router.post("/{fid}/submit", status_code=status.HTTP_201_CREATED)
def submit(
    fid: UUID,
    body: SubmissionWrite,
    request: Request,
    principal: Principal | None = Depends(optional_principal),
):
    doc = handlers.get_form()(GetForm(fid))
    if not doc or not doc["is_active"] or not readmodel.get_read_store().get(str(doc["project_id"])):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if not doc["is_public"] and principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required")
    # The left-most X-Forwarded-For entry is whatever the client typed. Uvicorn's
    # proxy-headers support rewrites request.client from trusted proxies only
    # (FORWARDED_ALLOW_IPS), so use that.
    ip = request.client.host if request.client else None
    try:
        sid = handlers.submit_form()(
            SubmitForm(
                fid,
                data=body.data,
                submitter=(principal.sub if principal else None),
                ip=ip,
                user_agent=request.headers.get("user-agent", ""),
            )
        )
    except FormValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.detail)
    except FormNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    return handlers.get_submission()(GetSubmission(fid, sid)) or {"id": str(sid)}


@router.post("/images")
async def upload_image(
    file: UploadFile, principal: Principal = Depends(require_principal)
):
    if not file or not file.filename:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "file required")
    # never trust the client's filename: keep only an allowlisted extension
    ext = PurePosixPath(file.filename.replace("\\", "/")).suffix.lower()
    if ext not in _IMAGE_EXTENSIONS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Unsupported image type. Allowed: {', '.join(sorted(_IMAGE_EXTENSIONS))}",
        )
    data = await read_limited(file, MAX_IMAGE_BYTES)
    try:
        url, fid = ImageKitStorage(get_settings()).upload(
            data, filename=f"{uuid4().hex}{ext}", folder="/uploads"
        )
    except Exception:
        log.exception("image upload failed")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Image upload failed. Try again later.")
    return {"url": url, "id": fid}
