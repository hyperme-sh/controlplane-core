"""Storage-owner-only raw ciphertext block recovery on a dedicated Kubo node."""
import base64
from contextlib import asynccontextmanager
from hashlib import sha256
import json
import os
import re
from urllib.parse import urlsplit

import anyio
import httpx

from api.domain.storage_scope import storage_tenant
from api.domain.tenant_objects import ObjectInputError, ObjectMetadata, ObjectUnavailable, TenantObjects, object_key

BLOCK_LIMIT = 1024 * 1024
PIN_LIMIT = 1024
_UNAVAILABLE = "IPFS recovery unavailable"
_writer = anyio.Lock()


def raw_cid(digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ObjectInputError("Invalid block ID")
    raw = bytes((1, 0x55, 0x12, 32)) + bytes.fromhex(digest)
    return "b" + base64.b32encode(raw).decode("ascii").lower().rstrip("=")


@asynccontextmanager
async def ipfs_offload(tenant):
    """Optional secondary TenantObjects for the dedicated tenant recovery worker."""
    owner = storage_tenant(tenant)
    configured = os.getenv("STORAGE_IPFS_TENANT_ID")
    if not configured:
        yield None
        return
    endpoint = os.getenv("STORAGE_IPFS_URL", "")
    token = os.getenv("STORAGE_IPFS_TOKEN", "")
    if (configured != str(owner) or not re.fullmatch(r"https://[A-Za-z0-9.-]+(:[1-9][0-9]{0,4})?", endpoint)
            or not urlsplit(endpoint).hostname or not re.fullmatch(r"[!-~]{20,4096}", token)):
        raise ObjectUnavailable(_UNAVAILABLE)
    try:
        origin = httpx.URL(endpoint)
    except (httpx.InvalidURL, ValueError):
        raise ObjectUnavailable(_UNAVAILABLE) from None
    async with httpx.AsyncClient(base_url=origin, headers={"Authorization": "Bearer " + token},
                                 timeout=5, follow_redirects=False, trust_env=False) as client:
        yield TenantObjects(owner, IpfsBlocks(owner, client))


class IpfsBlocks:
    def __init__(self, tenant, client):
        self.tenant = storage_tenant(tenant)
        self.client = client

    def _digest(self, key):
        digest = key.rsplit("/", 1)[-1]
        if key != object_key(self.tenant, digest):
            raise ObjectInputError("Wrong tenant or block key")
        return digest

    async def _rpc(self, action, params, limit, files=None):
        data = bytearray()
        try:
            with anyio.fail_after(8):
                async with self.client.stream("POST", "/api/v0/" + action, params=params, files=files,
                                              headers={"Accept-Encoding": "identity"}) as response:
                    if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                        raise ObjectUnavailable(_UNAVAILABLE)
                    async for chunk in response.aiter_bytes(65536):
                        if len(data) + len(chunk) > limit:
                            raise ObjectUnavailable(_UNAVAILABLE)
                        data.extend(chunk)
            if action == "block/get":
                return bytes(data)
            reply = json.loads(data)
            if not isinstance(reply, dict):
                raise ObjectUnavailable(_UNAVAILABLE)
            return reply
        except (httpx.HTTPError, TimeoutError, ValueError, RecursionError):
            raise ObjectUnavailable(_UNAVAILABLE) from None

    async def _pins(self):
        reply = await self._rpc("pin/ls", {"type": "direct", "stream": "false"}, PIN_LIMIT * 256)
        pins = {} if not reply else reply.get("Keys")
        if not isinstance(pins, dict) or any(not isinstance(item, dict) or item.get("Type") != "direct"
                                             for item in pins.values()):
            raise ObjectUnavailable(_UNAVAILABLE)
        return pins

    async def _pin(self, action, cid):
        reply = await self._rpc(action, {"arg": cid, "recursive": "false"}, 1024)
        if reply.get("Pins") != [cid]:
            raise ObjectUnavailable(_UNAVAILABLE)

    async def put(self, key, body, metadata):
        digest = self._digest(key)
        cid = raw_cid(digest)
        data = body.read(BLOCK_LIMIT + 1)
        if (not 1 <= len(data) <= BLOCK_LIMIT or metadata != ObjectMetadata(len(data), digest)
                or sha256(data).hexdigest() != digest):
            raise ObjectInputError("Invalid ciphertext block")
        async with _writer:
            pins = await self._pins()
            if cid in pins:
                return False
            if len(pins) >= PIN_LIMIT:
                raise ObjectUnavailable("IPFS pin limit reached")
            reply = await self._rpc("block/put", {"cid-codec": "raw", "mhtype": "sha2-256", "mhlen": "32",
                "pin": "false", "allow-big-block": "false"}, 1024, {"file": ("block", data)})
            if reply.get("Key") != cid or reply.get("Size") != len(data):
                raise ObjectUnavailable(_UNAVAILABLE)
            await self._pin("pin/add", cid)
            return True

    async def _block(self, digest):
        cid = raw_cid(digest)
        if cid not in await self._pins():
            return None
        data = await self._rpc("block/get", {"arg": cid}, BLOCK_LIMIT)
        if not data or sha256(data).hexdigest() != digest:
            raise ObjectUnavailable(_UNAVAILABLE)
        return data

    async def head(self, key):
        digest = self._digest(key)
        data = await self._block(digest)
        return ObjectMetadata(len(data), digest) if data else None

    async def read(self, key, start, length):
        data = await self._block(self._digest(key))
        if not data or start < 0 or length < 1 or start + length > len(data):
            raise ObjectUnavailable(_UNAVAILABLE)
        yield data[start:start + length]

    async def delete(self, key):
        cid = raw_cid(self._digest(key))
        async with _writer:
            if cid in await self._pins():
                await self._pin("pin/rm", cid)
