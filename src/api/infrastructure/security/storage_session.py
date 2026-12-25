"""Tenant object service access from the gateway's bounded API-key token."""
import time
import re
from uuid import UUID

from fastapi import HTTPException, Request
from api.infrastructure.security.api_key_exchange_jwt import try_decode_api_key_session_jwt
from api.domain.storage_scope import storage_tenant

SCOPES = {"read": "storage:objects:read", "write": "storage:objects:write", "delete": "storage:objects:delete"}
SCOPES.update({"records." + operation: "storage:records:" + operation for operation in ("read", "write", "delete")})
SCOPES.update({"media." + operation: "storage:media:" + operation for operation in ("read", "write", "delete")})
for audience in ("s3rch", "hypermesh", "portal"):
    for kind in ("cache", "outbox"):
        for operation in (("read",) if kind == "cache" else ("read", "write")):
            SCOPES[f"experiments.{audience}.{kind}.{operation}"] = f"storage:experiments:{audience}:{kind}:{operation}"
SCOPES.update({"vault." + operation: "storage:vault:" + operation for operation in ("read", "write")})
SCOPES["media.payload.write"] = "storage:media:payload:write"
SCOPES["media.payload.read"] = "storage:media:payload:read"
SCOPES["media.observe"] = "storage:media:observe"
SCOPES["media.retire"] = "storage:media:retire"
SCOPES["group.wrap.read"] = "storage:groups:wraps:read"
SCOPES["group.wrap.write"] = "storage:groups:wraps:write"
SCOPES["group-allocations.issue"] = "storage:group-allocations:issue"
SCOPES["allocations.issue"] = "storage:allocations:issue"
SCOPES["replays.consume"] = "storage:replays:consume"


def request_operation(method: str, path: str) -> str | None:
    if path.startswith('/api/v1/storage/groups/'):
        if method in ('GET','PUT') and re.fullmatch(r'/api/v1/storage/groups/wraps/set_p_[a-f0-9]{192}_[a-f0-9]{32}/[a-f0-9]{64}',path):
            return 'group.wrap.read' if method=='GET' else 'group.wrap.write'
        return None
    if method in ("GET","PUT") and re.fullmatch(r"/api/v1/storage/media/payloads/media_p_[0-9a-f]{192}_[0-9a-f]{32}/(ciphertext|wrap)/[0-9a-f]{64}",path):
        return "media.payload.read" if method=="GET" else "media.payload.write"
    if method=="GET" and re.fullmatch(r"/api/v1/storage/media/payloads/media_p_[0-9a-f]{192}_[0-9a-f]{32}/ciphertext",path):
        return "media.payload.read"
    if method == "POST" and path == "/api/v1/storage/media/observe":
        return "media.observe"
    if path.startswith("/api/v1/storage/media/"):
        return "media.retire" if method == "POST" and path == "/api/v1/storage/media/retire" else None
    if path.startswith("/api/v1/storage/group-allocations/"):
        return "group-allocations.issue" if method == "POST" and path == "/api/v1/storage/group-allocations/issue" else None
    if path.startswith("/api/v1/storage/allocations/"):
        return "allocations.issue" if method == "POST" and path == "/api/v1/storage/allocations/issue" else None
    if path.startswith("/api/v1/storage/replays/"):
        return "replays.consume" if method == "POST" else None
    if path.startswith("/api/v1/storage/records/vault"):
        if method in ("GET", "PUT") and re.fullmatch(r"/api/v1/storage/records/vault/[a-f0-9]{64}", path):
            return "vault.read" if method == "GET" else "vault.write"
        return None
    operation = {"GET": "read", "HEAD": "read", "PUT": "write", "DELETE": "delete"}.get(method)
    if path.startswith("/api/v1/storage/records/experiments/"):
        name = path[len("/api/v1/storage/records/experiments/"):]
        cache = re.fullmatch(r"(s3rch|hypermesh|portal)-cache", name)
        outbox = re.fullmatch(r"(s3rch|hypermesh|portal)-outbox-[a-f0-9]{64}", name)
        if cache and operation == "read":
            return f"experiments.{cache[1]}.cache.read"
        if outbox and operation in ("read", "write"):
            return f"experiments.{outbox[1]}.outbox.{operation}"
        return None
    if operation and path.startswith("/api/v1/storage/records/"):
        # Private media grant records never inherit the public-feed record scope.
        namespace = path[len("/api/v1/storage/records/"):].split("/", 1)[0]
        return ("media." if namespace == "media" else "records.") + operation
    return operation


def storage_session(token: str, operation: str, now: int | None = None) -> UUID:
    if operation not in SCOPES or not isinstance(token, str) or not 1 <= len(token) <= 16384:
        raise HTTPException(status_code=401, detail="Storage authentication required")
    claims = try_decode_api_key_session_jwt(token)
    try:
        if not claims or claims.get("azp") != "controlplane-api-key":
            raise ValueError()
        at = int(time.time()) if now is None else now
        issued, expires = claims.get("iat"), claims.get("exp")
        if type(issued) is not int or type(expires) is not int or not 0 <= issued <= at < expires or expires - issued > 300:
            raise ValueError()
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.startswith("apikey:") or str(UUID(subject[7:])) != subject[7:]:
            raise ValueError()
        value = claims.get("https://spanopticon.dev/tenant_id")
        tenant = storage_tenant(value)
        if str(tenant) != value:
            raise ValueError()
        scope = claims.get("scope")
        if not isinstance(scope, str) or len(scope) > 4096 or SCOPES[operation] not in scope.split():
            raise HTTPException(status_code=403, detail="Storage scope required")
        return tenant
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=401, detail="Invalid storage authentication") from exc


def request_tenant(request: Request) -> UUID:
    auth = request.headers.get('authorization', '')
    if len(request.headers.getlist('authorization')) != 1 or not auth.startswith('Bearer ') or auth.count(' ') != 1:
        raise HTTPException(401, 'Storage authentication required')
    operation = request_operation(request.method, request.url.path)
    tenant = storage_session(auth[7:], operation)
    supplied = request.headers.getlist('x-tenant-id')
    if supplied and supplied != [str(tenant)]:
        raise HTTPException(403, 'Storage tenant mismatch')
    return tenant


async def authenticated_tenant(request: Request) -> UUID:
    try:
        return request_tenant(request)
    except HTTPException as error:
        if error.status_code != 401:
            raise
    from api.infrastructure.security.storage_browser import browser_tenant
    auth = request.headers.getlist("authorization")
    if len(auth) != 1 or not auth[0].startswith("Bearer ") or auth[0].count(" ") != 1:
        raise HTTPException(401, "Storage authentication required")
    operation = request_operation(request.method, request.url.path)
    return await browser_tenant(request, auth[0][7:], operation, SCOPES)
