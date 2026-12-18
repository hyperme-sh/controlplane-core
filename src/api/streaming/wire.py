"""Consume Plane wire grants without retries or refunds."""
from dataclasses import dataclass
from uuid import uuid4
import asyncio
import os
import json
import httpx
from .contracts import Refused, uuid

CAP = 32_000_000_000


@dataclass(frozen=True)
class WireGrant:
    reservation: str
    consumer: str
    generation: str
    purpose: str
    reserved_bytes: int
    expires_at: int


def amount(value):
    if type(value) is not int or not 1 <= value <= CAP:
        raise Refused('Invalid wire allowance')
    return value


class WireBudget:
    """Each failed or ambiguous reservation is abandoned permanently."""

    def __init__(self, tenant, generation, consumer, purpose):
        self.tenant = uuid(tenant)
        self.generation, self.consumer = uuid(generation), uuid(consumer)
        if purpose not in ('turn', 'mediamtx'):
            raise Refused('Unsupported company wire purpose')
        self.purpose = purpose

    async def _request(self, operation, reservation, size, expires=None):
        body = dict(tenant=self.tenant, generation=self.generation, consumer=self.consumer,
                    purpose=self.purpose, reservation=uuid(reservation), reserved_bytes=amount(size))
        if expires is not None:
            body['expires_at'] = expires
        token = os.getenv('PLANE_STORAGE_WIRE_TOKEN', '').strip()
        origin = os.getenv('HYPERMESH_PLANE_URL') or os.getenv('PLANE_SERVICE_URL') or ''
        try:
            url = httpx.URL(origin.strip())
            if (not token or url.scheme != 'https' or not url.host or url.userinfo
                    or url.query or url.fragment or url.path != '/'):
                raise ValueError()
            target = url.join('/api/v1/hypermesh/internal/storage/wire/' + operation)
            async with asyncio.timeout(0.7), httpx.AsyncClient(
                trust_env=False, follow_redirects=False
            ) as client:
                async with client.stream('POST', target, json=body,
                                         headers={'Authorization': f'Bearer {token}'}) as response:
                    if response.status_code != 200:
                        raise ValueError()
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > 2048:
                            raise ValueError()
                        data.extend(chunk)
            row = json.loads(data)
            if (not isinstance(row, dict) or set(row) != set(body) | {'expires_at', 'now'}
                    or any(type(row[k]) is not type(v) or row[k] != v for k, v in body.items())):
                raise ValueError()
            now, end = row['now'], row['expires_at']
            if (type(now) is not int or type(end) is not int or now < 0
                    or not now + 2 < end <= min(now + 60, (now // 86400 + 1) * 86400)):
                raise ValueError()
            return end, end - now - 2
        except (ValueError, TimeoutError, httpx.HTTPError, httpx.InvalidURL):
            raise Refused('Wire accounting unavailable') from None

    async def reserve(self, reserved_bytes):
        reservation = str(uuid4())
        expires, _ = await self._request('reserve', reservation, reserved_bytes)
        return WireGrant(reservation, self.consumer, self.generation, self.purpose, reserved_bytes, expires)

    async def remaining(self, grant):
        if (type(grant) is not WireGrant or grant.consumer != self.consumer
                or grant.generation != self.generation or grant.purpose != self.purpose
                or type(grant.expires_at) is not int):
            raise Refused('Wire consumer mismatch')
        _, remaining = await self._request('verify', grant.reservation, grant.reserved_bytes, grant.expires_at)
        return remaining
