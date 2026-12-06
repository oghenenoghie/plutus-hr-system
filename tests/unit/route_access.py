"""Who can call each API route, worked out from the route's dependencies.

Every route's role gates (require_roles) and permission gates
(require_permission, require_any_permission) are found by walking its FastAPI dependency tree. A
permission gate is evaluated against each role's default permissions
(app.domain.permissions.DEFAULT_ROLE_PERMISSIONS), without per-membership
overrides. A route with several gates admits a role only if every gate does.

Checks made inside a route's body (for example a manager seeing only their
own department) are not visible here; they don't change with how the gate
is declared, which is what this matrix guards.

Regenerate the committed fixture after an intended access change with:
    uv run python -m tests.unit.route_access > tests/unit/route_access_matrix.json
"""

import inspect
import json
from collections.abc import Callable, Iterator
from typing import Any

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts

from app.core.deps import get_current_claims
from app.domain.permissions import DEFAULT_ROLE_PERMISSIONS, Permission
from app.models.membership import Role

PUBLIC = "public"
ROLES = tuple(role.value for role in Role)


def _walk(dependant: Dependant) -> Iterator[Callable[..., Any]]:
    for sub in dependant.dependencies:
        if sub.call is not None:
            yield sub.call
        yield from _walk(sub)


def _gate(call: Callable[..., Any]) -> frozenset[str] | None:
    """The roles a gate admits, or None when `call` isn't a role or
    permission gate."""
    qualname = getattr(call, "__qualname__", "")
    if qualname == "require_roles.<locals>._check":
        allowed = inspect.getclosurevars(call).nonlocals["allowed"]
        return frozenset(role.value for role in allowed)
    if qualname == "require_permission.<locals>._check":
        permission: Permission = inspect.getclosurevars(call).nonlocals["permission"]
        return _holders(permission)
    if qualname == "require_any_permission.<locals>._check":
        permissions: tuple[Permission, ...] = inspect.getclosurevars(call).nonlocals["permissions"]
        return frozenset().union(*(_holders(permission) for permission in permissions))
    return None


def _holders(permission: Permission) -> frozenset[str]:
    return frozenset(
        role for role in ROLES if permission in DEFAULT_ROLE_PERMISSIONS.get(role, frozenset())
    )


def route_access(dependant: Dependant) -> str | list[str]:
    calls = list(_walk(dependant))
    if get_current_claims not in calls:
        return PUBLIC
    admitted = set(ROLES)
    for call in calls:
        roles = _gate(call)
        if roles is not None:
            admitted &= roles
    return sorted(admitted)


def access_matrix(app: FastAPI) -> dict[str, str | list[str]]:
    """{"GET /api/v1/bills": ["accountant", "admin", ...], ...} for every
    route, keyed by method and path. "public" means no login is needed."""
    matrix: dict[str, str | list[str]] = {}
    # iter_route_contexts resolves included routers, so each context has the
    # full path and the dependencies added by include_router as well.
    for context in iter_route_contexts(app.routes):
        if not isinstance(context.original_route, APIRoute):
            continue
        access = route_access(context.dependant)
        for method in sorted((context.methods or set()) - {"HEAD", "OPTIONS"}):
            matrix[f"{method} {context.path}"] = access
    return dict(sorted(matrix.items()))


if __name__ == "__main__":
    from app.main import app

    print(json.dumps(access_matrix(app), indent=2))
