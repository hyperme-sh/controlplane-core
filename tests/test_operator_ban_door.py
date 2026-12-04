import json
import uuid

import httpx
import pytest

from api.domain.operator import doors
from api.domain.operator.bans import BanBook


@pytest.fixture
def owner(monkeypatch, tmp_path):
    token_file = tmp_path / "host-authority-token"
    token_file.write_text("a" * 64 + "\n")
    monkeypatch.setenv("HOST_IDENTITY_OWNER_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("HOST_IDENTITY_OWNER_URL", "https://user.test/")
    return token_file


@pytest.fixture
def mock_owner(monkeypatch):
    client = httpx.Client

    def install(handler):
        def make_client(**options):
            assert options["timeout"] == 8
            assert options["follow_redirects"] is False
            assert options["trust_env"] is False
            return client(transport=httpx.MockTransport(handler), **options)

        monkeypatch.setattr(doors.httpx, "Client", make_client)

    return install


def decision(query, is_banned, **changes):
    return {
        "version": 1,
        "tenant_id": query["tenant_id"],
        "request_id": query["request_id"],
        "operation": "bans",
        "observed_at": "2026-12-04T12:00:00Z",
        "active": None,
        "member": None,
        "banned": is_banned,
        **changes,
    }


def owner_response(body, *, status=200, cache_control="no-store"):
    return httpx.Response(
        status, headers={"Cache-Control": cache_control},
        stream=httpx.ByteStream(json.dumps(body).encode()),
    )


@pytest.mark.parametrize("kind", ["user", "group", "device"])
def test_ban_lookup_checks_the_exact_tenant_and_observes_lifts(owner, mock_owner, kind):
    tenant, other_tenant, subject = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    active = {(str(tenant), kind, str(subject))}
    requests = []

    def handler(request):
        assert request.method == "POST"
        assert str(request.url) == "https://user.test/api/v1/internal/host-authority"
        assert request.headers["Authorization"] == "Bearer " + "a" * 64
        query = json.loads(request.content)
        target = query["tenant_id"]
        assert request.headers["X-Tenant-ID"] == target
        assert query == {
            "version": 1,
            "request_id": str(uuid.UUID(query["request_id"])),
            "tenant_id": target,
            "operation": "bans",
            f"{kind}s": [str(subject)],
        }
        requests.append(query["request_id"])
        return owner_response(decision(query, (target, kind, str(subject)) in active))

    mock_owner(handler)
    assert doors.subject_banned(tenant, kind, subject) is True
    assert doors.subject_banned(other_tenant, kind, subject) is False
    active.clear()
    assert doors.subject_banned(tenant, kind, subject) is False
    assert len(set(requests)) == 3


@pytest.mark.parametrize("changes", [
    {"tenant_id": str(uuid.uuid4())},
    {"request_id": str(uuid.uuid4())},
    {"operation": "member"},
    {"version": 2},
    {"version": True},
    {"observed_at": "invalid"},
    {"banned": "false"},
    {"banned": None},
    {"padding": " " * 4096},
])
def test_invalid_decision_cannot_clear_a_ban(owner, mock_owner, changes):
    mock_owner(lambda request: owner_response(decision(json.loads(request.content), False, **changes)))
    assert doors.subject_banned(uuid.uuid4(), "user", uuid.uuid4()) is True


@pytest.mark.parametrize("status, cache_control", [(302, "no-store"), (403, "no-store"), (200, "public")])
def test_untrusted_response_cannot_clear_a_ban(owner, mock_owner, status, cache_control):
    def handler(request):
        return owner_response(decision(json.loads(request.content), False), status=status, cache_control=cache_control)

    mock_owner(handler)
    assert doors.subject_banned(uuid.uuid4(), "user", uuid.uuid4()) is True


def test_owner_timeout_cannot_clear_a_ban(owner, mock_owner):
    def handler(request):
        raise httpx.ReadTimeout("owner timed out", request=request)

    mock_owner(handler)
    assert doors.subject_banned(uuid.uuid4(), "device", uuid.uuid4()) is True


@pytest.mark.parametrize("url", ["", "https://user.test/base", "https://user:pass@user.test"])
def test_invalid_owner_origin_denies_without_sending_token(monkeypatch, owner, mock_owner, url):
    monkeypatch.setenv("HOST_IDENTITY_OWNER_URL", url)
    mock_owner(lambda _: pytest.fail("invalid origin must never receive the token"))
    assert doors.subject_banned(uuid.uuid4(), "user", uuid.uuid4()) is True


def test_missing_token_file_denies_without_a_request(owner, mock_owner):
    owner.unlink()
    mock_owner(lambda _: pytest.fail("a missing credential must prevent the request"))
    assert doors.subject_banned(uuid.uuid4(), "user", uuid.uuid4()) is True


def test_local_active_ban_still_denies_without_a_request(monkeypatch, owner, mock_owner):
    tenant, subject = uuid.uuid4(), uuid.uuid4()
    book = BanBook()
    book.ban(tenant_id=tenant, subject_kind="group", subject_id=subject, reason="test", created_by="test")
    monkeypatch.setattr(doors, "ban_book", lambda: book)
    mock_owner(lambda _: pytest.fail("a local denial must not need a request"))
    assert doors.subject_banned(tenant, "group", subject) is True
