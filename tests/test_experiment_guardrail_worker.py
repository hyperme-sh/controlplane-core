"""Private worker provider and credential-file contracts."""
import os
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from api import experiment_guardrails as worker


def test_query_credential_file_must_be_private_regular_and_owned(tmp_path):
    path = tmp_path / "secret"
    path.write_text("a" * 32)
    path.chmod(0o600)
    assert worker.private_secret(str(path)) == "a" * 32
    path.chmod(0o644)
    with pytest.raises(ValueError): worker.private_secret(str(path))
    path.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError): worker.private_secret(str(link))
    os.link(path, tmp_path / "hardlink")
    with pytest.raises(ValueError): worker.private_secret(str(path))
    with pytest.raises(ValueError): worker.private_secret("relative")


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_controller_worker_scopes_and_closes_provider(scoped_provider, monkeypatch, failed):
    tenant = UUID("12345678-1234-4234-8234-123456789abc")
    scoped_provider(worker, tenant, "objects")
    disable = AsyncMock(return_value=("signup",))
    if failed:
        disable.side_effect = ValueError("query unavailable")
    monkeypatch.setattr(worker, "listing", lambda _: ("records", "page"))
    monkeypatch.setattr(worker, "disable_regressed", disable)
    if failed:
        with pytest.raises(ValueError): await worker.tick(tenant, "hyperme.sh", "metrics")
    else:
        assert await worker.tick(tenant, "hyperme.sh", "metrics") == ("signup",)
    assert disable.await_args.kwargs == {"tenant": tenant, "audience": "hyperme.sh"}
    assert disable.await_args.args[1] == "metrics"
