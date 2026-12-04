"""Door checks for active operator bans."""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Literal

import httpx
from pydantic import AwareDatetime, BaseModel, StrictBool, StrictInt

from api.domain.operator.bans import SUBJECT_KINDS, ban_book


class _BanDecision(BaseModel):
    version: StrictInt
    request_id: uuid.UUID
    tenant_id: uuid.UUID
    operation: Literal["bans"]
    observed_at: AwareDatetime
    banned: StrictBool


def _owner_banned(tenant_id: uuid.UUID, subject_kind: str, subject_id: uuid.UUID) -> bool:
    try:
        origin = httpx.URL(os.environ.get("HOST_IDENTITY_OWNER_URL", "").strip())
        token_file = os.environ.get("HOST_IDENTITY_OWNER_TOKEN_FILE")
        if (
            origin.scheme not in {"http", "https"}
            or not origin.host
            or origin.userinfo
            or origin.path != "/"
            or origin.query
            or origin.fragment
            or not token_file
        ):
            return True
        token = Path(token_file).read_text(encoding="utf-8").strip()
        if not re.fullmatch("[a-f0-9]{64}", token):
            return True

        request_id = uuid.uuid4()
        tenant = str(tenant_id)
        with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
            with client.stream(
                "POST",
                origin.copy_with(path="/api/v1/internal/host-authority"),
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Tenant-ID": tenant,
                    "Accept-Encoding": "identity",
                },
                json={
                    "version": 1,
                    "request_id": str(request_id),
                    "tenant_id": tenant,
                    "operation": "bans",
                    f"{subject_kind}s": [str(subject_id)],
                },
            ) as response:
                cache_control = response.headers.get("Cache-Control", "").lower().split(",")
                if response.status_code != 200 or "no-store" not in {value.strip() for value in cache_control}:
                    return True
                body = bytearray()
                for chunk in response.iter_raw(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > 4096:
                        return True
        decision = _BanDecision.model_validate_json(body)
    except (OSError, ValueError, httpx.HTTPError, httpx.InvalidURL):
        # Unavailable authority cannot clear a ban.
        return True

    if decision.version != 1 or decision.request_id != request_id or decision.tenant_id != tenant_id:
        return True
    return decision.banned


def subject_banned(
    tenant_id: uuid.UUID,
    subject_kind: str,
    subject_id: uuid.UUID,
) -> bool:
    if subject_kind not in SUBJECT_KINDS:
        return True
    if ban_book().active_row(tenant_id, subject_kind, subject_id) is not None:
        return True
    return _owner_banned(tenant_id, subject_kind, subject_id)
