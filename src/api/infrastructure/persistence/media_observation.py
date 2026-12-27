"""Read-only registry and provider metadata for a separately scoped observer."""
import re
from uuid import UUID
from api.domain.media_allocation_grant import AllocationRejected
from api.domain.tenant_objects import ObjectInputError, ObjectMetadata, ObjectUnavailable
from api.domain.tenant_records import RecordConflict
from api.infrastructure.externals.media_retirement_backend import RETIRED, media_key


def observation_request(object, references):
    if type(object) is not str or not re.fullmatch(r'media_p_[0-9a-f]{192}_[0-9a-f]{32}', object):
        raise ObjectInputError('Invalid observation object')
    if type(references) is not list or len(references) > 8:
        raise ObjectInputError('Invalid observation references')
    seen = set()
    for ref in references:
        if (type(ref) is not dict or set(ref) != {'kind', 'digest'} or
                ref['kind'] not in ('ciphertext', 'wrap') or type(ref['digest']) is not str or
                not re.fullmatch('[0-9a-f]{64}', ref['digest'])):
            raise ObjectInputError('Invalid observation reference')
        key = (ref['kind'], ref['digest'])
        if key in seen:
            raise ObjectInputError('Duplicate observation reference')
        seen.add(key)


async def observe_media(media, *, object, references, guard, include_allocation=False):
    """Observe tenant metadata without holding its lock during provider I/O.

    Requested digests need the caller's retained pre-cleanup membership snapshot.
    Registry snapshots must match before and after external observations; this
    is not an atomic provider/registry transaction or an authorization to mutate.
    """
    observation_request(object, references)
    first = await media.snapshot(object, guard, include_allocation)
    store = media.store
    if store.principal is not None:
        held = {(r["kind"], r["digest"]) for r in first["references"]}
        if any((r["kind"], r["digest"]) not in held for r in references):
            raise AllocationRejected("Unowned media reference")
    if references and first["providerLocation"] != media.location:
        raise RecordConflict("Media provider binding unavailable")
    observed = []
    for ref in references:
        guard()
        metadata = await media.backend.head(media_key(UUID(store.tenant), ref['kind'], ref['digest']))
        if metadata is None:
            state, length = 'missing', None
        elif metadata == RETIRED:
            state, length = 'retired', 0
        elif (isinstance(metadata, ObjectMetadata) and metadata.sha256 == ref['digest'] and
              type(metadata.size) is int and (33 if ref['kind'] == 'ciphertext' else 1) <= metadata.size <= (64*1024*1024 if ref['kind'] == 'ciphertext' else 65536)):
            state, length = 'present', metadata.size
        else:
            raise ObjectUnavailable('Invalid provider observation')
        observed.append({**ref, 'state': state, 'length': length})
    guard()
    if references:
        second = await media.snapshot(object, guard, include_allocation)
        if first != second:
            raise RecordConflict('Media observation changed')
    if store.principal is not None:
        first["quota"] = {k: v for k, v in first["quota"].items() if k in ("ownerBytes", "ownerObjects")}
    return {**first, 'observed': observed}
