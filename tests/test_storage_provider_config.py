"""Deployment configuration unit contracts; no database or provider connections."""
import base64
from contextlib import contextmanager
import json
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from api.storage import configure_provider as module

TENANT = "43bb14cb-bcc2-4a45-8ca0-2b1f85ac817a"


def config():
    key = base64.b64encode(b"a" * 64).decode()
    return {"version": 1, "tenant_id": TENANT, "network": "s3r.ch", "provider": "azure",
        "account": "privatetenant", "container": "objects",
        "connection_string": f"DefaultEndpointsProtocol=https;AccountName=privatetenant;AccountKey={key};EndpointSuffix=core.windows.net"}


def desired():
    return module.validate(config(), TENANT, "s3r.ch")


@pytest.mark.parametrize("field,value", [
    ("version", True), ("version", 2), ("tenant_id", "00000000-0000-0000-0000-000000000000"),
    ("network", "other"), ("provider", "s3"), ("account", "different"), ("account", "a.b"),
    ("container", "a--b"), ("container", "a/b"), ("container", None), ("connection_string", None),
])
def test_binding_and_closed_schema(field, value):
    data = config()
    data[field] = value
    with pytest.raises(ValueError):
        module.validate(data, TENANT, "s3r.ch")


@pytest.mark.parametrize("replacement", [
    "DefaultEndpointsProtocol=http", "AccountName=evil", "AccountKey=bad!", "AccountKey=YQ==",
    "EndpointSuffix=example.com", "AccountName=privatetenant;AccountName=privatetenant",
])
def test_connection_rejects_endpoint_and_credential_ambiguity(replacement):
    data = config()
    key = replacement.split("=", 1)[0]
    data["connection_string"] = ";".join(replacement if part.startswith(key + "=") else part
        for part in data["connection_string"].split(";"))
    with pytest.raises(ValueError):
        module.validate(data, TENANT, "s3r.ch")


def test_connection_rejects_sas_and_endpoint_overrides():
    for suffix in (";BlobEndpoint=https://example.com", ";SharedAccessSignature=x", ";AccountKey=", ";broken"):
        data = config()
        data["connection_string"] += suffix
        with pytest.raises(ValueError):
            module.validate(data, TENANT, "s3r.ch")


def test_normalization_and_initial_idempotency():
    data = config()
    data["connection_string"] = ";".join(reversed(data["connection_string"].split(";"))) + ";"
    value = module.validate(data, TENANT, "s3r.ch")
    assert value == desired()
    row = {**value, "id": UUID(TENANT), "tenant_id": UUID(TENANT)}
    assert module.fingerprint(row) == module.fingerprint(value)


def test_private_file_and_size_limits(tmp_path):
    path = tmp_path / "provider.json"
    path.write_text(json.dumps(config()))
    path.chmod(0o600)
    assert module.private_json(str(path)) == config()
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        module.private_json(str(link))
    path.chmod(0o644)
    with pytest.raises(ValueError):
        module.private_json(str(path))
    path.chmod(0o400)
    assert module.private_json(str(path)) == config()
    path.chmod(0o600)
    for content in ('{"version":1,"version":1}', '[]', ' ' * 8193):
        path.write_text(content)
        with pytest.raises(ValueError):
            module.private_json(str(path))
