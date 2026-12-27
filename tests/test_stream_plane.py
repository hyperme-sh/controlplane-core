import json
from uuid import uuid4

import httpx
import pytest

from api.streaming.contracts import Refused, Scope, Subject
from api.streaming.plane import PlaneStreams


def identifier():
    return str(uuid4())


@pytest.fixture
def relay(monkeypatch):
    tenant, generation, controller = identifier(), identifier(), identifier()
    monkeypatch.setenv("PLANE_STORAGE_URL", "https://plane.invalid")
    monkeypatch.setenv("PLANE_STORAGE_STREAM_TOKEN", identifier())
    binding = dict(tenant_id=tenant, generation=generation, controller_id=controller)
    row = dict(tenant_id=tenant, generation=generation, reservation_id=identifier(),
               room="room", principal="user", action="publish", source_ip="192.0.2.1",
               path=f"stream/{tenant.replace('-', '')}/{uuid4().hex}", issued_at=100, expires_at=110,
               reserved_bytes=3910000, phase=0, media_session=None)
    calls, responses = [], []

    def send(request):
        assert request.url.host == "plane.invalid"
        assert request.url.path.startswith("/api/v1/hypermesh/internal/storage/streams/")
        assert request.headers["X-Tenant-ID"] == tenant
        assert request.headers["Authorization"].startswith("Bearer ")
        calls.append((request.url.path.split("/")[-1], json.loads(request.content)))
        response = responses.pop(0)
        if isinstance(response, int):
            return httpx.Response(response)
        return httpx.Response(200, json=response)

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(send), **kw))
    return PlaneStreams(tenant), binding, row, calls, responses


@pytest.mark.asyncio
async def test_admission(relay):
    ledger, binding, row, calls, replies = relay
    generation, reservation = row["generation"], row["reservation_id"]
    session, digest = identifier(), "a" * 64
    active = dict(row, phase=1, media_session=session)
    close = dict(tenant_id=ledger.tenant, controller_id=binding["controller_id"],
                 reservation_id=reservation, pending_only=True)
    replies.extend([binding, row, row, active, 409, dict(tenant_id=ledger.tenant, sessions=[active]), close])
    async with ledger:
        await ledger.acquire(generation)
        scope = Scope(Subject(ledger.tenant, "user"), "room", "publish", "192.0.2.1")
        pending = await ledger.reserve(scope, generation, reservation, digest, 100, 110)
        assert await ledger.lookup(row["path"], digest, generation) == pending
        await ledger.consume(pending, session, 101)
        with pytest.raises(Refused):
            await ledger.consume(pending, session, 101)
        assert await ledger.outstanding(generation) == [active]
        await ledger.close(reservation, pending_only=True)
    assert [name for name, _ in calls] == ["acquire", "reserve", "lookup", "consume",
                                            "consume", "outstanding", "close"]
    assert all(body["controller_id"] == binding["controller_id"] for _, body in calls[1:])
    assert calls[3][1]["token_hash"] == digest
    assert calls[-1][1] == close


@pytest.mark.asyncio
async def test_controller_refusals(relay):
    ledger, binding, row, calls, replies = relay
    replies.extend([409, dict(binding, generation=identifier()), binding,
                    dict(tenant_id=ledger.tenant, sessions=[dict(row, tenant_id=identifier())]), 409])
    async with ledger:
        for _ in range(2):
            with pytest.raises(Refused):
                await ledger.acquire(row["generation"])
        await ledger.acquire(row["generation"])
        for _ in range(2):
            with pytest.raises(Refused):
                await ledger.outstanding(row["generation"])
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_disabled_policy_only_closes(relay):
    ledger, binding, row, calls, replies = relay
    owner = dict(tenant_id=ledger.tenant, controller_id=binding["controller_id"])
    replies.extend([403, dict(owner, sessions=[row]),
                    dict(owner, reservation_id=row["reservation_id"], pending_only=False)])
    async with ledger:
        with pytest.raises(Refused):
            await ledger.acquire(row["generation"])
    assert [op for op, _ in calls] == ["acquire", "acquire-cleanup", "close"]


def test_path_is_bound_to_exact_tenant_and_hex_suffix(relay):
    ledger, _, row, _, _ = relay
    path = row["path"]
    for invalid in (path + "0", path[:-1], path[:-1] + "G", f"stream/{uuid4().hex}/{uuid4().hex}"):
        with pytest.raises(Refused):
            ledger.session(dict(row, path=invalid))


@pytest.mark.asyncio
async def test_restart_renews_while_closing_full_ledger():
    from api.streaming.runtime import reconcile

    class Ledger:
        remaining = list(range(22))
        polls = []

        async def outstanding(self, generation):
            self.polls.append(len(self.remaining))
            return [{"reservation_id": i} for i in self.remaining]

        async def close(self, reservation):
            self.remaining.remove(reservation)

    store = Ledger()
    await reconcile(store, identifier())
    assert store.polls == [22, 18, 14, 10, 6, 2, 0]


@pytest.mark.asyncio
async def test_disabled_full_ledger_reacquires_after_expiry(relay, monkeypatch):
    ledger, _, row, calls, replies = relay
    waits = []

    async def delay(seconds):
        waits.append(seconds)

    monkeypatch.setattr("api.streaming.plane.asyncio.sleep", delay)
    rows = [dict(row, reservation_id=identifier()) for _ in range(22)]
    replies.append(403)
    for start in range(0, 22, 3):
        owner = dict(tenant_id=ledger.tenant, controller_id=identifier())
        replies.append(dict(owner, sessions=rows[start:]))
        replies.extend(dict(owner, reservation_id=r["reservation_id"], pending_only=False)
                       for r in rows[start:start + 3])
    async with ledger:
        with pytest.raises(Refused):
            await ledger.acquire(row["generation"])
    assert not replies
    assert len([op for op, _ in calls if op == "close"]) == 22
    assert waits[::2] == [1.1] * 8
    assert all(4 < seconds <= 5.1 for seconds in waits[1::2])
