import importlib.util
import ast
from importlib.metadata import requires
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call
import pytest


def test_service_implementations_are_not_dependencies():
    for name in ('user_service', 'auth_service', 'hypermesh_service', 'aiuditor_service'):
        assert importlib.util.find_spec(name) is None
    import operator_ban_store
    assert callable(operator_ban_store.subject_banned_sync)


def test_shared_session_context_resets():
    from api.infrastructure.persistence import db_session as old
    from controlplane_tenancy import db_session as owner
    session = Mock()
    token = old.set_db_session(session)
    try:
        assert owner.get_db_session() is session
    finally:
        old.reset_db_session(token)
    with pytest.raises(RuntimeError):
        owner.get_db_session()


def test_nested_contract_pin_is_standard_metadata():
    dep, = [d for d in requires('controlplane-core') if d.startswith('operator-ban-store ')]
    assert dep == 'operator-ban-store @ git+https://github.com/hyperme-sh/user-service.git@17b11625766e6ceb2c631f58d02211d776f94bae#subdirectory=core/user-service/contracts'


def test_core_package_has_no_broker_imports_or_dependencies():
    import api

    removed = {"redis", "celery", "flower"}
    for requirement in requires("controlplane-core"):
        assert not any(requirement.lower().startswith(name) for name in removed), requirement
    for path in Path(api.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert not any(alias.name.split(".")[0] in removed for alias in node.names), path
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in removed, path


@pytest.mark.asyncio
async def test_core_streams_repeated_authenticated_requests_without_a_response_cache(monkeypatch):
    import httpx
    from starlette.responses import StreamingResponse
    from starlette.routing import Route

    from api import app
    from api.interfaces.middlewares import audit_logs_read_middleware, database_middleware

    assert all(middleware.cls.__name__ != "RedisCacheMiddleware" for middleware in app.user_middleware)
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(database_middleware, "get_session_maker", lambda: lambda: session)
    monkeypatch.setattr(audit_logs_read_middleware, "resolve_me_optional_from_token", AsyncMock(return_value=None))
    monkeypatch.setattr(audit_logs_read_middleware, "capture_audit_log", AsyncMock())

    handler = Mock(side_effect=[b"\xff\x01", b"\xff\x02"])

    async def stream(request):
        body = handler(request.headers["authorization"])

        async def chunks():
            yield body
            yield b"\x80\x00"

        return StreamingResponse(chunks(), media_type="application/octet-stream")

    path = "/api/v1/cache-contract"
    monkeypatch.setattr(app.router, "routes", [Route(path, stream), *app.router.routes])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        for payload in (b"\xff\x01\x80\x00", b"\xff\x02\x80\x00"):
            response = await client.get(path, headers={"Authorization": "Bearer contract-token"})
            assert response.status_code == 200
            assert response.headers["content-type"] == "application/octet-stream"
            assert response.content == payload

    assert handler.call_args_list == [call("Bearer contract-token"), call("Bearer contract-token")]


def test_health_and_version_aliases_http(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.interfaces.api_controllers.health_endpoint import router as health
    from api.interfaces.api_controllers.version_endpoint import router as version
    monkeypatch.delenv('CPEDGE_HYPERMESH_SERVICE_URL',raising=False)
    monkeypatch.setenv('SERVICE_NAME','core-package-test')
    app=FastAPI()
    app.include_router(health)
    app.include_router(version)
    with TestClient(app) as client:
        assert client.get('/health/').json()=={'status':'Ok'}
        assert client.get('/version').json()['service']=='core-package-test'
