"""Private Plane ledger client for a single relay controller."""
import asyncio
import os

import httpx

from api.storage.plane import storage_origin
from .contracts import BYTES_PER_SECOND, Refused, Scope, Subject, uuid


def require(condition):
    if not condition:
        raise Refused("Stream ledger unavailable")


class PlaneStreams:
    def __init__(self, tenant):
        self.tenant = uuid(tenant)
        self.binding = None

    async def __aenter__(self):
        token = os.getenv("PLANE_STORAGE_STREAM_TOKEN", "").strip()
        origin = httpx.URL(storage_origin())
        require(token and origin.scheme == "https" and origin.host and not origin.userinfo
                and not origin.query and not origin.fragment and origin.path == "/")
        self.client = httpx.AsyncClient(
            base_url=origin.join("/api/v1/hypermesh/internal/storage/streams/"),
            headers={"Authorization": "Bearer " + token, "X-Tenant-ID": self.tenant},
            trust_env=False, follow_redirects=False, timeout=0.7)
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    async def call(self, operation, body):
        try:
            async with asyncio.timeout(0.7):
                response = await self.client.post(operation, json=body)
            if operation == "acquire" and response.status_code == 403:
                await self.cleanup_disabled()
            require(response.status_code == 200)
            data = response.json()
            require(type(data) is dict and data.get("tenant_id") == self.tenant)
            return data
        except (httpx.HTTPError, ValueError, TimeoutError):
            raise Refused("Stream ledger unavailable") from None

    async def acquire(self, generation):
        require(self.binding is None)
        body = dict(tenant_id=self.tenant, generation=uuid(generation))
        data = await self.call("acquire", body)
        require(data == dict(body, controller_id=uuid(data.get("controller_id"))))
        self.binding = data

    async def cleanup_disabled(self):
        # Plane forbids renewing a cleanup-only lease. Reacquire a fresh
        # snapshot after expiry if more rows remain. A competing owner or
        # re-enabled policy stops recovery immediately.
        previous = 23
        while True:
            data = await self.call("acquire-cleanup", dict(tenant_id=self.tenant))
            acquired = asyncio.get_running_loop().time()
            rows = data.get("sessions")
            require(type(rows) is list and len(rows) < previous)
            self.binding = dict(controller_id=uuid(data.get("controller_id")))
            await asyncio.sleep(1.1)
            # Allow 0.7s for acquisition, 1.1s for the watchdog and
            # 3 x 0.7s for close, leaving 1.1s of margin.
            for row in rows[:3]:
                await self.close(self.session(row)["reservation_id"])
            if len(rows) <= 3:
                return
            previous = len(rows)
            elapsed = asyncio.get_running_loop().time() - acquired
            await asyncio.sleep(max(0, 5.1 - elapsed))

    def policy(self, generation):
        require(self.binding and self.binding.get("generation") == generation)
        return self.binding

    def scope(self, row):
        return Scope(Subject(self.tenant, row["principal"]), row["room"], row["action"], row["source_ip"])

    def session(self, row):
        fields = {"tenant_id", "reservation_id", "generation", "room", "principal", "action",
                  "source_ip", "path", "issued_at", "expires_at", "reserved_bytes", "phase", "media_session"}
        require(type(row) is dict and row.keys() == fields and row["tenant_id"] == self.tenant)
        uuid(row["reservation_id"])
        uuid(row["generation"])
        self.scope(row)
        prefix = "stream/" + self.tenant.replace("-", "") + "/"
        path = row["path"]
        require(type(path) is str and len(path) == len(prefix) + 32 and path.startswith(prefix)
                and all(c in "0123456789abcdef" for c in path[len(prefix):]))
        require(all(type(row[k]) is int for k in ("issued_at", "expires_at", "reserved_bytes", "phase")))
        duration = row["expires_at"] - row["issued_at"]
        require(0 < duration <= 3600 and duration * BYTES_PER_SECOND == row["reserved_bytes"])
        require(row["phase"] in (0, 1))
        if row["phase"]:
            uuid(row["media_session"])
        else:
            require(row["media_session"] is None)
        return row

    async def reserve(self, scope, generation, reservation, token_hash, now, deadline):
        require(scope.subject.tenant == self.tenant)
        body = dict(self.policy(generation), reservation_id=uuid(reservation), token_hash=token_hash,
                    room=scope.room, principal=scope.subject.principal, action=scope.action,
                    source_ip=scope.ip, expires_at=deadline)
        row = self.session(await self.call("reserve", body))
        require(self.scope(row) == scope and row["reservation_id"] == reservation
                and row["generation"] == generation and now < row["expires_at"] <= deadline
                and row["phase"] == 0)
        return dict(row, token_hash=token_hash)

    async def lookup(self, path, token_hash, generation):
        body = dict(self.policy(generation), path=path, token_hash=token_hash)
        row = self.session(await self.call("lookup", body))
        require(row["path"] == path and row["generation"] == generation and row["phase"] == 0)
        return dict(row, token_hash=token_hash)

    async def consume(self, row, session, now):
        expected = row.copy()
        body = dict(self.policy(row["generation"]), path=row["path"], token_hash=expected.pop("token_hash"),
                    reservation_id=row["reservation_id"], media_session=uuid(session))
        require(now < row["expires_at"])
        active = self.session(await self.call("consume", body))
        require(active == dict(expected, phase=1, media_session=session))

    async def outstanding(self, generation):
        data = await self.call("outstanding", self.policy(generation))
        rows = data.get("sessions")
        require(type(rows) is list and len(rows) <= 22)
        return [self.session(row) for row in rows]

    async def close(self, reservation, *, pending_only=False):
        body = dict(tenant_id=self.tenant, controller_id=self.binding["controller_id"],
                    reservation_id=uuid(reservation), pending_only=pending_only)
        require(await self.call("close", body) == body)
