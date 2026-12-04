"""Project membership gating, shared by every project-scoped router and the MCP tools."""
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, HTTPException, status

from api.deps import Principal, require_principal
from domain.projects.aggregate import role_at_least
from infrastructure.persistence import projects as readmodel


@dataclass
class RoleContext:
	pid: UUID
	principal: Principal
	role: str
	doc: dict


def require_role(minimum: str):
	"""Dependency factory — gate a project route on the caller's membership role.

	404 if the project doesn't exist, 403 if the caller isn't a member or lacks
	the required role. Role comes from the read model (eventually consistent).
	"""

	def dep(pid: UUID, principal: Principal = Depends(require_principal)) -> RoleContext:
		return role_context(pid, principal, minimum)

	return dep


def role_context(pid: UUID, principal: Principal, minimum: str) -> RoleContext:
	"""The check behind require_role, callable outside a request (e.g. MCP tools)."""
	store = readmodel.get_read_store()
	doc = store.get(str(pid))
	if doc is None:
		raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
	role = store.get_role(str(pid), principal.sub)
	if not role_at_least(role, minimum):
		raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient role for this project")
	return RoleContext(pid=pid, principal=principal, role=role or "", doc=doc)
