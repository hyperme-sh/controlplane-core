"""Verify edge-forwarded s3rch-web access tokens independently in Storage."""
import os
import re
from time import monotonic
from urllib.parse import urlsplit

import anyio
import httpx
import jwt
from fastapi import HTTPException

from api.domain.media_allocation_grant import owner_key_hex
from api.domain.storage_scope import storage_tenant

CLIENT = "s3rch-web"
_cache = None
_refresh = anyio.Lock()


async def _key(issuer, kid):
    global _cache
    async with _refresh:
        if not _cache or _cache[0] != issuer or monotonic() >= _cache[1]:
            async with httpx.AsyncClient(trust_env=False, timeout=4, follow_redirects=False) as client:
                response = await client.get(issuer + "/protocol/openid-connect/certs")
                response.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(response.json()).keys
            _cache = issuer, monotonic() + 60, keys
        key, = (k for k in _cache[2] if k.key_id == kid and k.public_key_use in (None, "sig")
                and k.algorithm_name == "RS256")
        return key.key


async def browser_tenant(request, token, operation, scopes):
    issuer = os.getenv("KEYCLOAK_ISSUER", "")
    fixed = os.getenv("S3RCH_SPANOPTICON_TENANT_ID", "")
    try:
        url = urlsplit(issuer)
        if (not fixed or not url.hostname or url.scheme != "https" or url.username is not None or
                url.query or url.fragment or issuer.endswith("/") or not 1 <= len(token) <= 16384):
            raise ValueError()
        tenant = storage_tenant(fixed)
        header = jwt.get_unverified_header(token)
        if header["alg"] != "RS256" or not isinstance(header["kid"], str) or not header["kid"]:
            raise ValueError()
        key = await _key(issuer, header["kid"])
        claims = jwt.decode(token, key, algorithms=["RS256"], issuer=issuer, audience=CLIENT,
                            options={"require": ["iat", "exp", "sub"]})
        if (claims.get("azp") != CLIENT or claims.get("typ") != "Bearer" or not claims["sub"].strip()
                or claims["sub"].startswith(("apikey:", "service-account-"))
                or any(k in claims for k in ("purpose", "act", "client_id"))
                or type(claims["iat"]) is not int or type(claims["exp"]) is not int):
            raise ValueError()
        principal = claims["principal"]
        owner_key_hex(principal)
        owner_key_hex(claims["currentKey"])
    except (ValueError, TypeError, KeyError, AttributeError, jwt.PyJWTError, httpx.HTTPError, httpx.InvalidURL):
        raise HTTPException(401, "Invalid storage authentication") from None
    if (str(tenant) != fixed or request.headers.getlist("x-tenant-id") != [fixed] or request.url.query
            or any(claims.get(k, fixed) != fixed for k in ("tenant", "tenant_id", "https://spanopticon.dev/tenant_id"))):
        raise HTTPException(403, "Storage tenant mismatch")
    path = request.url.path.removeprefix("/api/v1/storage/")
    allowed = (
        operation in ("media.payload.read", "media.payload.write", "media.observe", "media.retire", "allocations.issue")
        or (operation in ("read", "write") and re.fullmatch("objects/[0-9a-f]{64}", path))
        or (operation in ("records.read", "records.write", "media.read", "media.write")
            and re.fullmatch("records/(cache|recovery|media)/[A-Za-z0-9_-]{1,128}", path))
    )
    scope = claims.get("scope")
    if not allowed or not isinstance(scope, str) or scopes[operation] not in scope.split(" "):
        raise HTTPException(403, "Storage scope required")
    request.state.storage_principal = principal
    return tenant
