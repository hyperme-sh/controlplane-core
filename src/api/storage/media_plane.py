"""Storage provider I/O with allocations, references and retirement owned by Plane."""
import base64
from contextlib import asynccontextmanager, aclosing
from hashlib import sha256
import os
import re
from time import time
from uuid import UUID

import httpx

from api.storage.plane import storage_origin
from api.domain.media_allocation_grant import AllocationRejected, owner_key_hex
from api.domain.media_allocation_store import Reservation
from api.domain.media_retirement_request import RetirementScope, verify_retirement_request
from api.domain.tenant_objects import ObjectInputError, ObjectMetadata, ObjectUnavailable, ciphertext_spool
from api.domain.tenant_records import RecordConflict
from api.infrastructure.externals.media_retirement_backend import media_key, provider_location

UNAVAILABLE = "Storage registry unavailable"


def plane_tenant(tenant):
    return str(tenant) == os.getenv("S3RCH_SPANOPTICON_TENANT_ID")


class MissingAllocation(AllocationRejected):
    """Plane authenticated the recovery domain but found no matching object."""


async def exchange(operation, payload):
    token = os.getenv("PLANE_STORAGE_MEDIA_TOKEN", "").strip()
    try:
        url = httpx.URL(storage_origin())
        if (not token or url.scheme != "https" or not url.host or url.userinfo
                or url.query or url.fragment or url.path != "/"):
            raise ValueError()
        target = url.join("/api/v1/hypermesh/internal/storage/recovery/" + operation)
        async with httpx.AsyncClient(timeout=3, follow_redirects=False, trust_env=False) as client:
            response = await client.post(target, json=payload, headers={"Authorization": "Bearer " + token})
        if response.status_code == 409:
            raise RecordConflict("Media state changed")
        if response.status_code == 404 and response.json() == {"detail": "Missing allocation"}:
            raise MissingAllocation("Missing allocation")
        if response.status_code in (403, 404):
            raise AllocationRejected("Media access refused")
        if response.status_code != 200:
            raise ValueError()
        return response.json()
    except (RecordConflict, AllocationRejected):
        raise
    except (ValueError, httpx.HTTPError, httpx.InvalidURL):
        raise ObjectUnavailable(UNAVAILABLE) from None


def validate_references(row, location):
    refs = row.get("references")
    if (type(row.get("phase")) is not int or row["phase"] not in (0, 1, 2)
            or not isinstance(refs, list) or len(refs) > 129
            or (refs and (row["phase"] == 2 or not row.get("providerLocation")))
            or (location and row.get("providerLocation") not in (None, location))):
        raise ObjectUnavailable(UNAVAILABLE)
    seen = set()
    for ref in refs:
        if not isinstance(ref, dict) or set(ref) != {"kind", "digest", "length"}:
            raise ObjectUnavailable(UNAVAILABLE)
        kind, digest, length = ref["kind"], ref["digest"], ref["length"]
        lower, upper = (33, 64 * 1024 * 1024) if kind == "ciphertext" else (1, 65536)
        if (kind not in ("ciphertext", "wrap") or not isinstance(digest, str)
                or not re.fullmatch("[a-f0-9]{64}", digest) or type(length) is not int or not lower <= length <= upper):
            raise ObjectUnavailable(UNAVAILABLE)
        identity = (kind, digest if kind == "wrap" else None)
        if identity in seen:
            raise ObjectUnavailable(UNAVAILABLE)
        seen.add(identity)


class PlaneRegistry:
    def __init__(self, settings, principal):
        self.tenant, self.issuer, self.source = settings.tenant, settings.issuer, settings.source
        self.principal = principal
        self.keys = settings.request_keys
        if not plane_tenant(self.tenant) or settings.registry is not None:
            raise ObjectUnavailable(UNAVAILABLE)

    def store(self):
        return self

    def owner(self, object):
        if not isinstance(object, str) or not re.fullmatch(r"media_p_[0-9a-f]{192}_[0-9a-f]{32}", object):
            raise ObjectInputError("Invalid media object")
        raw = bytes.fromhex(object.split("_")[2])
        owner = ".".join(base64.urlsafe_b64encode(chunk).decode("ascii") for chunk in (raw[:48], raw[48:]))
        if (self.principal is not None and self.principal != owner) or owner_key_hex(owner) != raw.hex():
            raise AllocationRejected("Media owner mismatch")
        return owner

    async def call(self, operation, object, **fields):
        scope = dict(tenant=self.tenant, issuer=self.issuer, source=self.source, object=object, owner=self.owner(object))
        row = await exchange(operation, {**scope, **fields})
        if not isinstance(row, dict) or any(row.get(k) != v for k, v in scope.items()):
            raise ObjectUnavailable(UNAVAILABLE)
        validate_references(row, fields.get("location"))
        return row

    async def reserve(self, candidate, *, now, before_write):
        candidate.validate()
        scope = candidate.scope
        if self.owner(scope.object) != scope.owner:
            raise AllocationRejected("Media owner mismatch")
        before_write()
        row = await self.call("allocate", scope.object, allocation=candidate.allocation, issuedAt=candidate.issued_at,
                              expiresAt=candidate.expires_at, policyDigest=scope.policy_digest,
                              bindingDigest=scope.ownership_digest)
        if (row["phase"] or row.get("policyDigest") != scope.policy_digest
                or row.get("bindingDigest") != scope.ownership_digest):
            raise RecordConflict("Media allocation changed")
        held = Reservation(scope, row["allocation"], row["issuedAt"], row["expiresAt"])
        held.validate()
        before_write()
        return held


async def verified_copy(body, chunks, size, digest, guard, error):
    hashed, seen = sha256(), 0
    async for chunk in chunks:
        guard()
        if type(chunk) is not bytes or seen + len(chunk) > size:
            raise error("Invalid media bytes")
        seen += len(chunk)
        hashed.update(chunk)
        await body.write(chunk)
    if seen != size or hashed.hexdigest() != digest:
        raise error("Media checksum or size mismatch")
    await body.seek(0)


class PlaneMediaObjects:
    def __init__(self, store, backend):
        self.store, self.backend = store, backend
        self.location = provider_location(backend)

    async def snapshot(self, object, guard, include_allocation):
        guard()
        row = await self.store.call("observe", object, location=self.location)
        result = {k: row[k] for k in ("tenant", "issuer", "object", "owner", "phase", "command",
                                      "providerLocation", "references", "quota")}
        if include_allocation:
            scope = (self.store.tenant, self.store.issuer, object, row["allocation"])
            result["allocation"] = {
                "digest": sha256(("storage-media-allocation-v1\0" + "\0".join(scope)).encode()).hexdigest(),
                "ownerActive": row["ownerActive"],
            }
        guard()
        return result

    async def active(self, object, kind, guard, digest=None):
        state = await self.snapshot(object, guard, False)
        if state["phase"]:
            raise RecordConflict("Media retired")
        for ref in state["references"]:
            if ref["kind"] == kind and digest in (None, ref["digest"]):
                if state["providerLocation"] != self.location:
                    raise RecordConflict("Media provider changed")
                return ObjectMetadata(ref["length"], ref["digest"])
        if digest is not None:
            raise AllocationRejected("Media reference unavailable")
        return None

    async def put(self, *, object, owner, kind, digest, size, chunks, guard):
        if owner != self.store.owner(object):
            raise AllocationRejected("Media owner mismatch")
        key = media_key(UUID(self.store.tenant), kind, digest)
        async with ciphertext_spool() as body:
            await verified_copy(body, chunks, size, digest, guard, ObjectInputError)
            guard()
            # Charge first. A failed write retains a durable target for retry or retirement.
            row = await self.store.call("reference", object, location=self.location, kind=kind, digest=digest, length=size)
            if row["phase"] or {"kind": kind, "digest": digest, "length": size} not in row["references"]:
                raise RecordConflict("Media reference unavailable")
            metadata = ObjectMetadata(size, digest)
            created = await self.backend.put(key, body.wrapped, metadata)
            if not created and await self.backend.head(key) != metadata:
                raise ObjectUnavailable("Media provider unavailable")
            await self.active(object, kind, guard, digest)
            return created

    async def ciphertext_reference(self, *, object, guard):
        return await self.active(object, "ciphertext", guard)

    @asynccontextmanager
    async def open(self, *, object, kind, digest, guard):
        key = media_key(UUID(self.store.tenant), kind, digest)
        metadata = await self.active(object, kind, guard, digest)
        if await self.backend.head(key) != metadata:
            raise ObjectUnavailable("Media provider unavailable")
        async with ciphertext_spool() as body:
            async with aclosing(self.backend.read(key, 0, metadata.size)) as chunks:
                await verified_copy(body, chunks, metadata.size, digest, guard, ObjectUnavailable)
            if await self.active(object, kind, guard, digest) != metadata:
                raise RecordConflict("Media reference changed")
            yield body.wrapped, metadata

    async def begin(self, raw, *, object, owner, command, cancel):
        if self.store.owner(object) != owner:
            raise AllocationRejected("Media owner mismatch")
        scope = RetirementScope(self.store.issuer, self.store.tenant, self.store.source, object, owner, command)
        cancel()
        verify_retirement_request(raw, expected=scope, keys=self.store.keys, now=int(time()))
        row = await self.store.call("retire", object, location=self.location, command=command)
        if row.get("command") != command:
            raise RecordConflict("Media retirement conflict")
        return row["phase"]

    async def cleanup(self, *, object, command, guard):
        state = await self.snapshot(object, guard, False)
        if state["command"] != command or not state["phase"]:
            raise RecordConflict("Media retirement conflict")
        if state["phase"] == 2:
            return False
        # Plane removes shared references and fences exactly these final references.
        for ref in state["references"]:
            guard()
            await self.backend.retire(media_key(UUID(self.store.tenant), ref["kind"], ref["digest"]))
        guard()
        row = await self.store.call("finish", object, location=self.location, command=command)
        if row["phase"] != 2:
            raise RecordConflict("Media retirement incomplete")
        return True


class BrowserQuotaExceeded(Exception):
    """The configured tenant or owner has no capacity for this write."""


class BrowserBudget:
    def __init__(self, tenant, owner, backend):
        self.tenant, self.owner = str(tenant), owner
        self.location = provider_location(backend)

    async def reserve(self, key, size, previous=None):
        # Changes to a record always have a fresh revision. Retries under the
        # same precondition compete for the same slot and at most one can win.
        slot = sha256("\0".join((self.location, key, previous or "")).encode()).hexdigest()
        payload = dict(tenant=self.tenant, owner=self.owner, slot=slot, length=size)
        try:
            result = await exchange("reserve", payload)
        except AllocationRejected:
            raise BrowserQuotaExceeded() from None
        if result != payload:
            raise ObjectUnavailable(UNAVAILABLE)
