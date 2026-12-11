from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient

from app.core.deps import get_tenant_db, get_untenanted_db
from app.main import app


def test_all_db_dependencies_commit_before_response() -> None:
    """Every route using get_tenant_db or get_untenanted_db must run its
    yield-teardown on FastAPI's function exit stack so session.commit() finishes
    before the HTTP response is sent to the client.
    """
    db_deps = {get_tenant_db, get_untenanted_db}
    checked = 0
    misconfigured: list[str] = []

    def _visit(path: str, dependant: Dependant) -> None:
        nonlocal checked
        if dependant.call in db_deps:
            checked += 1
            if dependant.scope != "function":
                misconfigured.append(f"{path} ({dependant.call.__name__}: scope={dependant.scope})")
        for sub in dependant.dependencies:
            _visit(path, sub)

    for context in iter_route_contexts(app.routes):
        if isinstance(context.original_route, APIRoute):
            _visit(context.path, context.dependant)

    assert checked > 0
    assert misconfigured == []


def test_request_id_middleware_sets_and_propagates_header() -> None:
    client = TestClient(app)

    generated = client.get("/api/v1/health")
    assert generated.status_code == 200
    assert generated.headers.get("X-Request-ID")
    assert generated.headers.get("X-Content-Type-Options") == "nosniff"
    assert generated.headers.get("X-Frame-Options") == "DENY"
    assert generated.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"

    propagated = client.get("/api/v1/health", headers={"X-Request-ID": "req-test-123"})
    assert propagated.status_code == 200
    assert propagated.headers.get("X-Request-ID") == "req-test-123"
