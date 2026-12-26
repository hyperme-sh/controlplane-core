"""Plane owns allocation and reference state. Storage retains encrypted group wraps."""
import base64
from contextlib import aclosing, asynccontextmanager
from hashlib import sha256
from io import BytesIO
import re
from uuid import UUID

from api.domain.group_allocation_grant import AllocationRejected, _uuid, owner_key_hex
from api.domain.group_allocation_store import GroupReservation
from api.domain.tenant_objects import ObjectInputError, ObjectMetadata, ObjectUnavailable
from api.domain.tenant_records import RecordConflict
from api.infrastructure.externals.group_retirement_backend import group_key, provider_location
from api.storage import media_plane


class MissingGroup(AllocationRejected):
    """An authenticated lookup found no allocation."""


def owner(set_id):
    if not re.fullmatch(r"set_p_[a-f0-9]{192}_[a-f0-9]{32}", set_id):
        raise ObjectInputError("Invalid group identifier")
    raw = bytes.fromhex(set_id.split("_")[2])
    principal = ".".join(base64.urlsafe_b64encode(part).decode() for part in (raw[:48], raw[48:]))
    try:
        owner_key_hex(principal)
    except ValueError:
        raise AllocationRejected("Invalid group owner") from None
    return principal


class GroupRegistry:
    def __init__(self, settings):
        if not settings.plane or settings.registry is not None:
            raise ObjectUnavailable("Plane group binding required")
        self.tenant = _uuid(settings.tenant)
        self.issuer = _uuid(settings.issuer)
        self.source = _uuid(settings.source)

    async def call(self, operation, set_id, **fields):
        scope = dict(tenant=self.tenant, issuer=self.issuer, source=self.source,
                     object=set_id, owner=owner(set_id))
        try:
            row = await media_plane.exchange(operation, {**scope, **fields})
        except media_plane.MissingAllocation:
            raise MissingGroup("Missing group allocation") from None
        except media_plane.AllocationRejected:
            raise AllocationRejected("Group access refused") from None
        if (not isinstance(row, dict) or any(row.get(k) != v for k, v in scope.items())
                or type(row.get("phase")) is not int or row["phase"] not in (0, 1, 2)):
            raise ObjectUnavailable("Invalid group scope")
        if row["phase"]:
            raise RecordConflict("Group retired")
        refs = row.get("references")
        if (not isinstance(refs, list) or len(refs) > 4096
                or (refs and not row.get("providerLocation"))
                or ("location" in fields and row.get("providerLocation") not in (None, fields["location"]))):
            raise ObjectUnavailable("Invalid group references")
        seen = set()
        for ref in refs:
            if (not isinstance(ref, dict) or set(ref) != {"kind", "digest", "length"}
                    or ref["kind"] != "wrap" or not isinstance(ref["digest"], str)
                    or not re.fullmatch("[a-f0-9]{64}", ref["digest"]) or ref["digest"] in seen
                    or type(ref["length"]) is not int or not 1 <= ref["length"] <= 65536):
                raise ObjectUnavailable("Invalid group wrap")
            seen.add(ref["digest"])
        return row

    async def reserve(self, candidate, *, now, before_write):
        candidate.validate()
        scope = candidate.scope
        if (scope.tenant, scope.issuer, scope.source) != (self.tenant, self.issuer, self.source):
            raise AllocationRejected("Group scope mismatch")
        binding = dict(predicate=scope.predicate, policyDigest=scope.policy_digest,
                       bindingDigest=scope.creation_digest)
        before_write()
        row = await self.call("allocate", scope.set_id, **binding, allocation=candidate.allocation,
                              issuedAt=candidate.issued_at, expiresAt=candidate.expires_at)
        if any(row.get(k) != v for k, v in binding.items()):
            raise RecordConflict("Group allocation changed")
        held = GroupReservation(scope, row.get("allocation"), row.get("issuedAt"), row.get("expiresAt"))
        held.validate()
        before_write()
        return held


class GroupWraps:
    def __init__(self, store, backend):
        self.store, self.backend = store, backend
        self.location = provider_location(backend)

    async def active(self, object, digest, guard):
        guard()
        row = await self.store.call("observe", object, location=self.location)
        for ref in row["references"]:
            if ref["digest"] == digest:
                return ObjectMetadata(ref["length"], digest)
        raise AllocationRejected("Group reference unavailable")

    async def put(self, *, object, owner, digest, size, chunks, guard):
        key = group_key(UUID(self.store.tenant), object, digest)
        if not 1 <= size <= 65536:
            raise ObjectInputError("Invalid group size")
        data = bytearray()
        async for chunk in chunks:
            guard()
            if type(chunk) is not bytes or len(data) + len(chunk) > size:
                raise ObjectInputError("Invalid group bytes")
            data.extend(chunk)
        if len(data) != size or sha256(data).hexdigest() != digest:
            raise ObjectInputError("Group checksum or size mismatch")
        guard()
        state = await self.store.call("observe", object, location=self.location)
        if state["owner"] != owner:
            raise AllocationRejected("Group owner mismatch")
        metadata = ObjectMetadata(size, digest)
        if await self.backend.head(key) not in (None, metadata):
            raise ObjectUnavailable("Group provider object unavailable")
        ref = dict(kind="wrap", digest=digest, length=size)
        guard()
        row = await self.store.call("reference", object, location=self.location, **ref)
        if ref not in row["references"]:
            raise RecordConflict("Group reference missing")
        guard()
        with BytesIO(data) as body:
            created = await self.backend.put(key, body, metadata)
        if not created and await self.backend.head(key) != metadata:
            raise ObjectUnavailable("Group provider unavailable")
        if await self.active(object, digest, guard) != metadata:
            raise RecordConflict("Group reference changed")
        return created

    @asynccontextmanager
    async def open(self, *, object, digest, guard):
        key = group_key(UUID(self.store.tenant), object, digest)
        metadata = await self.active(object, digest, guard)
        if await self.backend.head(key) != metadata:
            raise ObjectUnavailable("Group provider unavailable")
        data = bytearray()
        async with aclosing(self.backend.read(key, 0, metadata.size)) as chunks:
            async for chunk in chunks:
                guard()
                if type(chunk) is not bytes or len(data) + len(chunk) > metadata.size:
                    raise ObjectUnavailable("Invalid group bytes")
                data.extend(chunk)
        if len(data) != metadata.size or sha256(data).hexdigest() != digest:
            raise ObjectUnavailable("Group checksum or size mismatch")
        if await self.active(object, digest, guard) != metadata:
            raise RecordConflict("Group reference changed")
        with BytesIO(data) as body:
            yield body, metadata
