"""Storage process units with no database or provider connections."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request
from api import storage_app as runtime
from api.infrastructure.security import storage_session as sessions


def request(path='/api/v1/storage/objects/'+'a'*64, headers=None, method='GET'):
    return Request({'type':'http','method':method,'path':path,'headers':headers if headers is not None else [(b'authorization',b'Bearer unit')]})


@pytest.fixture
def db(monkeypatch):
    session = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock(), execute=AsyncMock())
    context = AsyncMock()
    context.__aenter__.return_value = session
    maker = Mock(return_value=context)
    monkeypatch.setattr(runtime, 'get_session_maker', lambda: maker)
    set_session, reset, guc = Mock(return_value='token'), Mock(), AsyncMock()
    monkeypatch.setattr(runtime, 'set_db_session', set_session)
    monkeypatch.setattr(runtime, 'reset_db_session', reset)
    monkeypatch.setattr(runtime, 'set_current_tenant_id_guc', guc)
    tenant = uuid4()
    verify = Mock(return_value=tenant)
    monkeypatch.setattr(sessions, 'storage_session', verify)
    return SimpleNamespace(session=session,maker=maker,reset=reset,guc=guc,tenant=tenant,verify=verify)


@pytest.mark.parametrize('method,operation',[('GET','read'),('HEAD','read'),('PUT','write'),('DELETE','delete')])
@pytest.mark.parametrize('records',[False,True,'access'])
@pytest.mark.asyncio
async def test_object_session_uses_signed_tenant_not_host_or_query(db,method,operation,records):
    req=request(('/api/v1/storage/records/cache/feed' + ('/access' if records == 'access' else '')) if records else '/api/v1/storage/objects/'+'a'*64,method=method)
    req.scope['query_string']=b'tenant_id=another'
    flow=runtime.request_database(req)
    await anext(flow)
    db.verify.assert_called_once_with('unit','records.'+operation if records else operation)
    db.guc.assert_awaited_once_with(db.session,db.tenant)
    with pytest.raises(StopAsyncIteration): await anext(flow)
    db.session.commit.assert_awaited_once()
    db.session.rollback.assert_not_awaited()
    db.reset.assert_called_once_with('token')


@pytest.mark.parametrize('headers', [[],[(b'authorization',b'Basic unit')],[(b'authorization',b'Bearer a b')],[(b'authorization',b'Bearer a'),(b'authorization',b'Bearer b')]])
@pytest.mark.asyncio
async def test_missing_or_ambiguous_authorization_never_opens_database(db,headers):
    with pytest.raises(HTTPException): await anext(runtime.request_database(request(headers=headers)))
    db.maker.assert_not_called()


@pytest.mark.asyncio
async def test_mismatched_or_duplicate_tenant_header_is_denied(db):
    for headers in [[(b'x-tenant-id',str(uuid4()).encode())],[(b'x-tenant-id',str(db.tenant).encode())]*2]:
        with pytest.raises(HTTPException):
            await anext(runtime.request_database(request(headers=[(b'authorization',b'Bearer unit'),*headers])))
    db.maker.assert_not_called()
    flow=runtime.request_database(request(headers=[(b'authorization',b'Bearer unit'),(b'x-tenant-id',str(db.tenant).encode())]))
    await anext(flow)
    await flow.aclose()
    db.session.rollback.assert_awaited_once()
    db.reset.assert_called_once_with('token')


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/v1/storage/objects/" + "a" * 64),
    ("GET", "/api/v1/storage/records/cache/feed"),
    ("POST", "/api/v1/storage/replays/cache/nonce"),
])
@pytest.mark.asyncio
async def test_provider_routes_enforce_tenant_without_database(db, method, path, monkeypatch):
    import httpx
    from api.interfaces.api_controllers import tenant_objects_endpoint as endpoint
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(endpoint, "get_storage_settings_repository", lambda: SimpleNamespace(get_active_for_tenant=lookup))
    headers = {"Authorization": "Bearer unit", "X-Tenant-ID": str(uuid4())}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url="http://unit") as client:
        response = await client.request(method, path, headers=headers)
        assert response.status_code == 403
        lookup.assert_not_awaited()
        headers["X-Tenant-ID"] = str(db.tenant)
        unavailable = await client.request(method, path, headers=headers)
        assert unavailable.status_code == 503
    lookup.assert_awaited_once_with(db.tenant)
    db.maker.assert_not_called()


@pytest.mark.asyncio
async def test_revoked_owner_never_opens_database(db):
    import httpx
    from api.interfaces.api_controllers import tenant_storage_admin_endpoint as endpoint

    async def revoked():
        raise HTTPException(403, "Denied")

    runtime.app.dependency_overrides[endpoint.storage_admin] = revoked
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url="http://unit") as client:
            response = await client.get("/api/v1/storage/tenant")
        assert response.status_code == 403
        db.maker.assert_not_called()
    finally:
        runtime.app.dependency_overrides.pop(endpoint.storage_admin)


@pytest.mark.asyncio
async def test_health_hides_database_details(db):
    assert await runtime.health()=={'status':'ok'}
    db.session.execute.side_effect=RuntimeError('private database details')
    with pytest.raises(HTTPException) as caught: await runtime.health()
    assert caught.value.status_code==503
    assert 'private' not in caught.value.detail


@pytest.mark.asyncio
async def test_startup_only_installs_session_and_disposes_engine(monkeypatch):
    engine=SimpleNamespace(dispose=AsyncMock())
    monkeypatch.setattr(runtime,'create_async_engine',Mock(return_value=engine))
    monkeypatch.setattr(runtime,'async_sessionmaker',Mock(return_value='maker'))
    configured=Mock()
    monkeypatch.setattr(runtime,'configure_session_maker',configured)
    async with runtime.startup(runtime.app): configured.assert_called_once_with('maker')
    engine.dispose.assert_awaited_once()


def test_only_storage_and_health_routes_are_exposed():
    paths=set(runtime.app.openapi()['paths'])
    assert paths=={'/version','/api/v1/storage/groups/wraps/{set_id}/{digest}','/api/v1/storage/group-allocations/issue','/api/v1/storage/media/observe','/api/v1/storage/media/payloads/{object}/ciphertext','/api/v1/storage/media/payloads/{object}/{kind}/{digest}','/api/v1/storage/media/retire','/api/v1/storage/allocations/issue','/api/v1/storage/replays/{namespace}/{nonce}','/health','/api/v1/storage/objects/{object_id}','/api/v1/storage/records/{namespace}/{name}','/api/v1/storage/records/{namespace}/{name}/access','/api/v1/storage/tenant','/api/v1/storage/tenant/configure','/api/v1/storage/tenant/{storage_id}/reset','/api/v1/storage/tenant/experiments/{audience}'}


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,status',[('plane',503),('missing',404),('ok',204)])
async def test_admin_uses_plane_without_local_transaction(db,failure,status):
    import httpx
    from api.interfaces.api_controllers import tenant_storage_admin_endpoint as endpoint
    from controlplane_api.exceptions import NotFoundException
    service=SimpleNamespace(reset_storage=AsyncMock())
    if failure=='plane': service.reset_storage.side_effect=HTTPException(503, 'Unavailable')
    if failure=='missing': service.reset_storage.side_effect=NotFoundException('Storage','private tenant details')
    runtime.app.dependency_overrides[endpoint.storage_admin]=lambda:SimpleNamespace(tenant=db.tenant,subject=str(uuid4()))
    runtime.app.dependency_overrides[endpoint.get_storage_settings_service]=lambda:service
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app,raise_app_exceptions=False),base_url='http://unit') as client:
            response=await client.patch('/api/v1/storage/tenant/'+str(uuid4())+'/reset')
        assert response.status_code==status
        db.maker.assert_not_called()
        service.reset_storage.assert_awaited_once()
        if failure=='missing': assert response.json()=={'detail':'Storage not found'}
    finally:
        runtime.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_observer_capacity_refuses_before_database_and_releases(db, monkeypatch):
    import anyio
    import httpx
    from api.interfaces.api_controllers import media_observation_endpoint as endpoint
    limiter = anyio.CapacityLimiter(2)
    monkeypatch.setattr(endpoint, 'capacity', limiter)
    media = Mock()
    runtime.app.dependency_overrides[endpoint.media_objects_service] = lambda: media
    observer = AsyncMock(return_value={'phase': 2})
    monkeypatch.setattr(endpoint, 'observe_media', observer)
    first, second = object(), object()
    limiter.acquire_on_behalf_of_nowait(first)
    limiter.acquire_on_behalf_of_nowait(second)
    body = {'object': 'media_p_' + 'a'*192 + '_' + 'b'*32, 'references': []}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url='http://unit') as client:
            response = await client.post('/api/v1/storage/media/observe', json=body, headers={'authorization':'Bearer unit'})
            assert response.status_code == 503
            db.maker.assert_not_called()
            observer.assert_not_awaited()
            limiter.release_on_behalf_of(first)
            response = await client.post('/api/v1/storage/media/observe', json=body, headers={'authorization':'Bearer unit'})
            assert response.status_code == 200
            assert limiter.borrowed_tokens == 1
            db.maker.assert_called_once()
            response = await client.post('/api/v1/storage/media/observe', json={})
            assert response.status_code == 401
            assert limiter.borrowed_tokens == 1
    finally:
        runtime.app.dependency_overrides.pop(endpoint.media_objects_service, None)
        limiter.release_on_behalf_of(second)


@pytest.mark.asyncio
async def test_group_admission_is_before_database_setup(monkeypatch):
    import httpx
    from api.interfaces.api_controllers import group_allocation_endpoint as endpoint
    calls=[]
    async def database():
        assert endpoint.capacity.borrowed_tokens==1
        calls.append('database')
        yield
    async def provider():
        assert endpoint.capacity.borrowed_tokens==1
        calls.append('provider')
        return SimpleNamespace(tenant=uuid4(),backend=None)
    monkeypatch.setattr(runtime.app.state,'group_allocation_issuers',{},raising=False)
    runtime.app.dependency_overrides[runtime.request_database]=database
    runtime.app.dependency_overrides[endpoint.records_store]=provider
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app),base_url='http://unit') as client:
            response=await client.post('/api/v1/storage/group-allocations/issue',json={})
        assert response.status_code==503
        assert calls==['database','provider']
        assert endpoint.capacity.borrowed_tokens==0
    finally:
        runtime.app.dependency_overrides.pop(runtime.request_database,None)
        runtime.app.dependency_overrides.pop(endpoint.records_store,None)
