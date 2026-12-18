"""Offline wire contracts. Plane owns the transaction and clock."""
import json
from uuid import uuid4

import httpx
import pytest

from api.streaming.contracts import Refused
from api.streaming.wire import CAP, WireBudget, amount


@pytest.fixture
def controller(monkeypatch):
    token = str(uuid4())
    monkeypatch.setenv('PLANE_STORAGE_WIRE_TOKEN', token)
    monkeypatch.setenv('HYPERMESH_PLANE_URL', 'https://plane.invalid')
    calls, result = [], {'now': 86390, 'expires_at': 86400}

    def respond(request):
        calls.append(request.url.path)
        assert request.headers['authorization'] == 'Bearer ' + token
        assert request.url.host == 'plane.invalid'
        if result.get('lost'):
            raise httpx.ReadTimeout('ambiguous commit')
        return httpx.Response(200, json={**json.loads(request.content), **result})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    return WireBudget(str(uuid4()), str(uuid4()), str(uuid4()), 'turn'), calls, result


@pytest.mark.asyncio
async def test_reserve_and_check(controller):
    budget, calls, result = controller
    grant = await budget.reserve(1000)
    assert grant.reserved_bytes == 1000 and grant.expires_at == 86400
    result['now'] = 86397
    assert await budget.remaining(grant) == 1
    assert [path.split('/')[-1] for path in calls] == ['reserve', 'verify']
    result['now'] = 86398
    with pytest.raises(Refused):
        await budget.remaining(grant)


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [{'lost': True}, {'expires_at': 86401}, {'now': 86398},
                                 {'reserved_bytes': True}, {'tenant': str(uuid4())},
                                 {'reservation': str(uuid4())}, {'padding': 'x' * 2048}])
async def test_no_retry_or_invalid_grant(controller, bad):
    budget, calls, result = controller
    result.update(bad)
    with pytest.raises(Refused):
        await budget.reserve(1)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_changed_allowance_or_expiry_rejected(controller):
    budget, _, result = controller
    grant = await budget.reserve(1000)
    for field, value in [('reserved_bytes', 999), ('expires_at', 86399)]:
        result[field] = value
        with pytest.raises(Refused):
            await budget.remaining(grant)
        result.pop(field)


def test_finite_cap_and_purpose():
    for value in (True, 0, -1, CAP+1, 1.5):
        with pytest.raises(Refused):
            amount(value)
    with pytest.raises(Refused):
        WireBudget(str(uuid4()), str(uuid4()), str(uuid4()), 'seed')
