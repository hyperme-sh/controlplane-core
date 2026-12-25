"""Kubo fixture with browser-compatible multipart and raw CID semantics."""
import base64
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import httpx
import pytest

from api.domain.tenant_objects import ObjectInputError, ObjectMetadata, ObjectUnavailable, TenantObjects, object_key
from api.infrastructure.externals import tenant_object_ipfs as ipfs


def browser_cid(data):
    raw = b"\x01\x55\x12\x20" + sha256(data).digest()
    return "b" + base64.b32encode(raw).decode().lower().rstrip("=")


class Node:
    def __init__(self):
        self.blocks = {}
        self.pins = set()

    def __call__(self, request):
        assert request.method == "POST"
        action = request.url.path.removeprefix("/api/v0/")
        cid = request.url.params.get("arg")
        if action == "pin/ls":
            if not self.pins:
                return httpx.Response(200, json={})
            return httpx.Response(200, json={"Keys": {c: {"Type": "direct"} for c in self.pins}})
        if action == "block/put":
            assert request.url.params["cid-codec"] == "raw" and request.url.params["pin"] == "false"
            data = request.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            self.blocks[browser_cid(data)] = data
            return httpx.Response(200, json={"Key": browser_cid(data), "Size": len(data)})
        if action == "block/get":
            return httpx.Response(200, content=self.blocks[cid])
        assert action in ("pin/add", "pin/rm") and cid in self.blocks
        assert request.url.params["recursive"] == "false"
        (self.pins.add if action == "pin/add" else self.pins.remove)(cid)
        return httpx.Response(200, json={"Pins": [cid]})


@pytest.mark.asyncio
async def test_kubo_block_roundtrip_and_unpin(monkeypatch):
    node, tenant = Node(), uuid4()
    monkeypatch.setattr(ipfs, "PIN_LIMIT", 1)
    data = b"opaque ciphertext"
    cid, digest = browser_cid(data), sha256(data).hexdigest()
    assert ipfs.raw_cid(digest) == cid
    async with httpx.AsyncClient(transport=httpx.MockTransport(node), base_url="https://fixture.invalid") as client:
        backend = ipfs.IpfsBlocks(tenant, client)
        objects = TenantObjects(tenant, backend)
        node.blocks[cid] = data
        assert await objects.head(digest) is None
        meta = ObjectMetadata(len(data), digest)
        key = object_key(tenant, digest)
        assert await backend.put(key, BytesIO(data), meta)
        assert not await backend.put(key, BytesIO(data), meta)
        assert node.pins == {cid} and node.blocks[cid] == data
        assert await objects.head(digest) == meta
        assert [x async for x in objects.read(digest, 1, 4)] == [data[1:5]]
        with pytest.raises(ObjectInputError):
            await backend.head(object_key(uuid4(), digest))
        with pytest.raises(ObjectInputError):
            await backend.put(key, BytesIO(b"x" * (1 + ipfs.BLOCK_LIMIT)), meta)
        other = sha256(b"x").hexdigest()
        with pytest.raises(ObjectUnavailable):
            await backend.put(object_key(tenant, other), BytesIO(b"x"), ObjectMetadata(1, other))
        node.blocks[cid] = b"corrupt"
        with pytest.raises(ObjectUnavailable):
            await objects.head(digest)
        await objects.delete(digest)
        await objects.delete(digest)
        assert not node.pins and await objects.head(digest) is None


@pytest.mark.asyncio
async def test_disabled_and_tenant_bound(monkeypatch):
    tenant = uuid4()
    monkeypatch.delenv("STORAGE_IPFS_TENANT_ID", raising=False)
    async with ipfs.ipfs_offload(tenant) as blocks:
        assert blocks is None
    monkeypatch.setenv("STORAGE_IPFS_TENANT_ID", str(tenant))
    monkeypatch.setenv("STORAGE_IPFS_URL", "https://private.invalid")
    monkeypatch.setenv("STORAGE_IPFS_TOKEN", uuid4().hex)
    async with ipfs.ipfs_offload(tenant) as blocks:
        assert isinstance(blocks.backend, ipfs.IpfsBlocks)
    with pytest.raises(ObjectUnavailable):
        async with ipfs.ipfs_offload(uuid4()):
            pytest.fail("Wrong tenant accepted")
