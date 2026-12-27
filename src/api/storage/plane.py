"""Storage's private Plane provider operations."""
import os
from uuid import UUID

import httpx
from fastapi import HTTPException

from api.domain.storage_scope import storage_tenant


def storage_origin():
    return (os.getenv("PLANE_STORAGE_URL") or os.getenv("HYPERMESH_PLANE_URL")
            or os.getenv("PLANE_SERVICE_URL") or "").strip()


async def providers(tenant, operation, *, body=None, previous=None, identifier=None, actor=None):
    tenant = storage_tenant(tenant)
    method, role, suffix = {
        "list": ("GET", "ADMIN", ""),
        "active": ("GET", "READ", ""),
        "configure": ("POST", "ADMIN", "/configure"),
        "deploy": ("POST", "DEPLOY", "/deploy"),
        "reset": ("DELETE", "ADMIN", "/reset"),
    }[operation]
    token = os.getenv(f"PLANE_STORAGE_{role}_TOKEN", "").strip()
    try:
        url = httpx.URL(storage_origin())
        if (not token or url.scheme != "https" or not url.host or url.userinfo
                or url.query or url.fragment or url.path != "/"):
            raise ValueError()
        headers = {"Authorization": f"Bearer {token}"}
        params = {}
        if operation == "active":
            params["active"] = "true"
        if operation == "deploy" and previous is not None:
            params["previous"] = previous
        if operation == "reset":
            suffix = "/" + str(UUID(str(identifier)))
            headers["X-Storage-Actor"] = actor
        target = url.join(f"/api/v1/hypermesh/internal/storage/{tenant}/providers{suffix}")
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            response = await client.request(method, target, json=body, params=params, headers=headers)
        if response.status_code in (400, 404, 409, 422):
            raise HTTPException(response.status_code, "Storage operation refused")
        if response.status_code != 200:
            raise ValueError()
        data = response.json()
        if operation in ("active", "list"):
            if not isinstance(data, list) or any(
                not isinstance(row, dict) or row.get("tenant_id") != str(tenant) for row in data
            ):
                raise ValueError()
            if operation == "active" and (len(data) > 1 or any(row.get("is_enabled") is not True for row in data)):
                raise ValueError()
        elif not isinstance(data, dict):
            raise ValueError()
        return data
    except (TypeError, ValueError, httpx.HTTPError, httpx.InvalidURL):
        raise HTTPException(503, "Storage settings unavailable") from None
