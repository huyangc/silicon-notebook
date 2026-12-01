import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.deps import repository
from app.core import readiness
from app.core.config import get_settings
from app.main import create_app
from app.models.schemas import NotebookCreate
from app.services.sqlite_repository import reset_request_user, set_request_user

PATH = "/api/agent-mcp/me"


@pytest.fixture
def agent(monkeypatch):
    monkeypatch.setenv("SILICON_NOTEBOOK_AUTH_OPTIONAL", "1")
    assert get_settings().auth_optional
    repo = repository()
    identity = repo._runtime.identity
    owner, session = identity.register_user_with_session("a00119001", "password")
    marker = set_request_user(owner)
    try:
        notebook = repo.create_notebook(NotebookCreate(name="Agent notebook"))
        other = repo.create_notebook(NotebookCreate(name="Other notebook"))
    finally:
        reset_request_user(marker)
    service = repo._runtime.memory_service
    profile = service.create_agent_profile(owner.id, "Companion", "")
    issued = service.issue_agent_token(
        owner.id, profile.id, ["read", "contribute"], notebook.id, [notebook.id], None
    )
    client = TestClient(create_app())
    try:
        yield client, service, owner, session, profile, issued, notebook, other
    finally:
        client.close()


def _assert_private_headers(response):
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"


def _assert_rejected(response, code, *secrets):
    assert response.status_code == 401
    _assert_private_headers(response)
    assert response.headers["www-authenticate"] == "Bearer"
    assert set(response.json()) == {"detail", "code"}
    assert response.json()["code"] == code
    for secret in secrets:
        assert secret not in response.text


@pytest.mark.parametrize("role", ["user", "admin"])
def test_agent_mcp_me_returns_live_owner_and_token_access(agent, role):
    client, service, owner, _session, profile, issued, notebook, other = agent
    display_name = "Notebook Owner"
    with service.store.database.write() as db:
        db.execute(
            "UPDATE users SET display_name=?, role=? WHERE id=?",
            (display_name, role, owner.id),
        )
    headers = {"Authorization": f"bEaReR {issued.token}"}
    response = client.get(PATH, headers=headers)
    assert response.status_code == 200
    _assert_private_headers(response)
    assert "www-authenticate" not in response.headers
    expected = {
        "id": owner.id,
        "display_name": display_name,
        "role": role,
        "token_id": issued.id,
        "profile_id": profile.id,
        "profile_name": profile.name,
        "scopes": ["read", "contribute"],
        "default_notebook_id": notebook.id,
        "notebook_ids": [notebook.id],
    }
    assert response.json() == expected

    service.update_agent_token_access(owner.id, issued.id, ["read"], other.id, [other.id], None)
    response = client.get(PATH, headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        **expected,
        "scopes": ["read"],
        "default_notebook_id": other.id,
        "notebook_ids": [other.id],
    }


def test_agent_mcp_me_rejects_missing_session_and_invalid_tokens(agent):
    client, _service, owner, session, _profile, issued, *_ = agent
    session_headers = {"Authorization": f"Bearer {session}"}
    assert client.get("/api/me").status_code == 200  # seeded admin fallback is enabled
    assert client.get("/api/me", headers=session_headers).json()["id"] == owner.id
    attempts = (
        {},
        session_headers,
        {"Authorization": f"Basic {issued.token}"},
        {"Authorization": f"Bearer\t{issued.token}"},
        {"Authorization": "Bearer snm_malformed"},
        {"Authorization": "Bearer snm_unknown.unknown-secret"},
        {"Authorization": f"Bearer snm_{issued.id}.wrong-secret"},
    )
    invalid = {"detail": "invalid or expired Agent token", "code": "token_invalid"}
    for headers in attempts:
        response = client.get(PATH, headers=headers)
        _assert_rejected(
            response, "token_invalid", issued.token, session, "wrong-secret", "unknown-secret"
        )
        assert response.json() == invalid


@pytest.mark.parametrize(
    "state, code",
    [
        ("token_revoked", "token_revoked"),
        ("token_expired", "token_expired"),
        ("profile_disabled", "profile_disabled"),
        ("owner_disabled", "owner_ineligible"),
        ("owner_missing", "owner_ineligible"),
    ],
)
def test_agent_mcp_me_discloses_inactive_reason_only_after_hash_match(agent, state, code):
    client, service, owner, _session, profile, issued, notebook, _other = agent
    if state == "token_revoked":
        service.revoke_agent_token(owner.id, issued.id)
    elif state == "token_expired":
        issued = service.issue_agent_token(
            owner.id, profile.id, ["read"], notebook.id, [notebook.id],
            (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        )
    elif state == "profile_disabled":
        service.update_agent_profile(profile.id, owner.id, {"status": "revoked"})
    elif state == "owner_disabled":
        repository()._runtime.identity.auth.set_account_status(
            owner.id, "disabled", actor_id="user-local"
        )
    else:
        # Simulate a legacy orphan without cascading away the credential.
        with service.store.database.connect() as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute(
                "UPDATE agent_profiles SET owner_id=? WHERE id=?", ("missing-owner", profile.id)
            )
            db.commit()

    secret = issued.token.partition(".")[2]
    response = client.get(PATH, headers={"Authorization": f"Bearer {issued.token}"})
    _assert_rejected(response, code, secret)
    response = client.get(PATH, headers={"Authorization": f"Bearer snm_{issued.id}.wrong-secret"})
    _assert_rejected(response, "token_invalid", secret, "wrong-secret")


def test_agent_token_auth_row_reads_no_plaintext(agent, monkeypatch):
    _client, service, owner, _session, _profile, issued, *_ = agent
    database = service.store.database
    connect = database.connect

    def authorize(action, table, column, _database, _trigger):
        if action == sqlite3.SQLITE_READ and (table, column) == ("agent_access_tokens", "token_plain"):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    @contextmanager
    def guarded_connect():
        with connect() as db:
            db.set_authorizer(authorize)
            try:
                yield db
            finally:
                db.set_authorizer(None)

    monkeypatch.setattr(database, "connect", guarded_connect)
    row = service.store.agent_token_auth_row(issued.id)
    assert "token_plain" not in row
    assert row["owner_display_name"] == owner.display_name
    assert row["owner_role"] == owner.role
    assert row["owner_status"] == "active"


def test_agent_mcp_me_waits_for_readiness(agent, monkeypatch):
    client, _service, _owner, _session, _profile, issued, *_ = agent
    monkeypatch.setattr(readiness, "is_ready", lambda: False)
    assert client.get(PATH, headers={"Authorization": f"Bearer {issued.token}"}).status_code == 503


def test_agent_mcp_me_enforces_mcp_require_https(agent, monkeypatch):
    _client, service, owner, _session, _profile, issued, *_ = agent
    monkeypatch.setenv("MCP_PUBLIC_URL", "https://notebook.example.test/mcp")
    monkeypatch.setenv("MCP_REQUIRE_HTTPS", "1")
    strict_app = create_app()
    headers = {"Authorization": f"Bearer {issued.token}"}

    # Remote plain HTTP is rejected with 403 before touching token auth.
    remote_http = TestClient(
        strict_app, base_url="http://notebook.example.test", client=("203.0.113.10", 44321)
    )
    try:
        res = remote_http.get(PATH, headers=headers)
        assert res.status_code == 403
        _assert_private_headers(res)
        assert res.json() == {"detail": "remote MCP transport requires HTTPS"}
        assert issued.token not in res.text
        assert service.store.agent_token_auth_row(issued.id)["last_used_at"] is None
    finally:
        remote_http.close()

    # Loopback plain HTTP remains allowed for co-located companion services.
    for loopback in ("127.0.0.1", "::1"):
        local_http = TestClient(
            strict_app, base_url="http://127.0.0.1:8000", client=(loopback, 44321)
        )
        try:
            res = local_http.get(PATH, headers=headers)
            assert res.status_code == 200
            assert res.json()["id"] == owner.id
        finally:
            local_http.close()

    # Remote HTTPS is allowed.
    remote_https = TestClient(
        strict_app, base_url="https://notebook.example.test", client=("203.0.113.10", 44321)
    )
    try:
        res = remote_https.get(PATH, headers=headers)
        assert res.status_code == 200
        assert res.json()["id"] == owner.id
    finally:
        remote_https.close()

    # Intranet default (MCP_REQUIRE_HTTPS=0) allows remote plain HTTP.
    monkeypatch.setenv("MCP_REQUIRE_HTTPS", "0")
    open_http = TestClient(
        create_app(), base_url="http://notebook.example.test", client=("203.0.113.10", 44321)
    )
    try:
        res = open_http.get(PATH, headers=headers)
        assert res.status_code == 200
        assert res.json()["id"] == owner.id
    finally:
        open_http.close()
