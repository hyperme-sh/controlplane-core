"""Configure an explicitly declared tenant through Plane.

This operator command is separate from the tenant administrator HTTP API. It
never creates tenants, grants privileges, or runs schema migrations.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import stat
import sys
from types import SimpleNamespace
from uuid import UUID

from api.storage.plane import providers


def private_json(path: str) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # NOSONAR: operator-supplied config path, opened O_NOFOLLOW and owner/mode-checked
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)):
            raise ValueError("Private owner-readable configuration required")
        data = stream.read(8193)
    if len(data) > 8192:
        raise ValueError("Provider configuration too large")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate provider field")
            result[key] = value
        return result
    result = json.loads(data, object_pairs_hook=unique)
    if not isinstance(result, dict):
        raise ValueError("Provider configuration must be an object")
    return result


def validate(value: dict, tenant: str, network: str) -> dict:
    fields = {"version", "tenant_id", "network", "provider", "account", "container", "connection_string"}
    if set(value) != fields or type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("Unknown provider configuration")
    if str(UUID(tenant)) != tenant or UUID(tenant).int == 0 or value["tenant_id"] != tenant:
        raise ValueError("Declared tenant binding required")
    if not network or value["network"] != network or value["provider"] != "azure":
        raise ValueError("Declared Azure network binding required")
    account, container, connection = (value[key] for key in ("account", "container", "connection_string"))
    if not isinstance(account, str) or not re.fullmatch(r"[a-z0-9]{3,24}", account):
        raise ValueError("Invalid Azure account")
    if (not isinstance(container, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])", container)
            or "--" in container):
        raise ValueError("Invalid private container")
    if not isinstance(connection, str) or len(connection) > 4096:
        raise ValueError("Invalid Azure connection")
    parts = {}
    for part in connection.rstrip(";").split(";"):
        key, sep, val = part.partition("=")
        if not sep or key in parts or not val or val != val.strip():
            raise ValueError("Invalid Azure connection")
        parts[key] = val
    if (set(parts) != {"DefaultEndpointsProtocol", "AccountName", "AccountKey", "EndpointSuffix"}
            or parts["DefaultEndpointsProtocol"] != "https" or parts["AccountName"] != account
            or parts["EndpointSuffix"] != "core.windows.net"):
        raise ValueError("Bound public Azure endpoint required")
    try:
        if len(base64.b64decode(parts["AccountKey"], validate=True)) != 64:
            raise ValueError("Invalid Azure key")
    except Exception:
        raise ValueError("Invalid Azure key") from None
    # Normalize field order so equivalent Azure strings are idempotent.
    normalized = ";".join(f"{key}={parts[key]}" for key in
        ("DefaultEndpointsProtocol", "AccountName", "AccountKey", "EndpointSuffix"))
    return {"tenant_id": tenant, "provider": "azure_blob", "is_enabled": True,
        "region": "", "aws_access_key": None, "aws_secret_key": None, "aws_bucket_name": None,
        "azure_connection_string": normalized, "azure_container_name": container, "updated_by_user_id": None}


FIELDS = ("tenant_id", "provider", "is_enabled", "region", "aws_access_key", "aws_secret_key",
    "aws_bucket_name", "azure_connection_string", "azure_container_name", "updated_by_user_id")


def fingerprint(value: dict) -> str:
    content = {key: str(value[key]) if key == "tenant_id" else value[key] for key in FIELDS}
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def check_provider(desired: dict) -> None:
    from api.interfaces.api_controllers.tenant_objects_endpoint import azure_store
    async with azure_store(SimpleNamespace(**desired)):
        pass


async def configure(desired, previous, probe=check_provider):
    if previous is not None and not re.fullmatch("[a-f0-9]{64}", previous):
        raise ValueError("Invalid previous configuration digest")
    await probe(desired)
    payload = dict(desired)
    tenant = payload.pop("tenant_id")
    result = await providers(tenant, "deploy", body=payload, previous=previous)
    if type(result.get("changed")) is not bool or result.get("sha256") != fingerprint(desired):
        raise ValueError("Unexpected provider response")
    return {"changed": result["changed"], "sha256": result["sha256"]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider-file", required=True)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--network", required=True)
    parser.add_argument("--previous-sha256")
    args = parser.parse_args(argv)
    try:
        desired = validate(private_json(args.provider_file), args.tenant, args.network)
        result = asyncio.run(configure(desired, args.previous_sha256))
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception:
        # Keep provider credentials and transport details private.
        print("Tenant provider configuration failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
