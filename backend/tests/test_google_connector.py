"""Google OAuth client setup, account linking, Google sign-in, and disconnect.

Every Google call goes to ``FakeGoogleOAuth`` on ``app.state.google_oauth``.
"""

import importlib.util
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from urllib.parse import parse_qs, urlsplit

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.security.login_throttle import build_login_throttle
from app.module.connector.domain.google_domain import LINK_SCOPES, LOGIN_SCOPES
from tests.conftest import UserClient
from tests.google_fake import (
    CALLBACK_URL,
    CLIENT_ID,
    CLIENT_SECRET,
    CLIENT_URL,
    LOGIN_URL,
    REDIRECT_URI,
    REFRESH_TOKEN,
    FakeGoogleOAuth,
    configure,
    finish,
    install,
    link,
    start_link,
    state_of,
)

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/c7a4e2f9b1d6_google_connector.py"
CONNECTORS = "/api/v1/connectors"
LINKED = "/connectors?google=linked"


def _error(location: str) -> str:
    query = parse_qs(urlsplit(location).query)
    assert query["google"] == ["error"], location
    return query["code"][0]


def _sign_in_with_google(client: TestClient, oauth: FakeGoogleOAuth) -> str:
    install(client, oauth)
    started = client.get(LOGIN_URL, follow_redirects=False)
    assert started.status_code == 302, started.text
    location = str(started.headers["location"])
    assert location.startswith("https://accounts.google.com/")
    return finish(client, state_of(location))


# -- OAuth client (root) ----------------------------------------------------------


def test_root_saves_the_client_after_a_passing_test_and_never_returns_the_secret(
    client: TestClient, owner_engine: Engine
) -> None:
    oauth = FakeGoogleOAuth()
    install(client, oauth)
    empty = client.get(CLIENT_URL)
    assert empty.status_code == 200
    assert empty.json()["configured"] is False
    assert client.get("/api/v1/auth/google/status").json() == {"enabled": False}

    saved = configure(client, oauth)
    assert saved["configured"] is True and saved["has_secret"] is True
    assert saved["client_id"] == CLIENT_ID and saved["verified_at"]
    assert CLIENT_SECRET not in client.get(CLIENT_URL).text
    assert oauth.tested[-1].client_secret == CLIENT_SECRET
    with owner_engine.connect() as connection:
        stored = connection.execute(
            text("SELECT client_secret_encrypted FROM connector_oauth_client")
        ).scalar_one()
    assert CLIENT_SECRET not in stored

    # A blank secret keeps the stored one and is tested with it.
    kept = client.put(
        CLIENT_URL,
        json={"client_id": CLIENT_ID, "client_secret": "", "redirect_uri": REDIRECT_URI},
    )
    assert kept.status_code == 200, kept.text
    assert oauth.tested[-1].client_secret == CLIENT_SECRET
    assert client.get("/api/v1/auth/google/status").json() == {"enabled": True}

    deleted = client.delete(CLIENT_URL)
    assert deleted.status_code == 204
    assert client.get(CLIENT_URL).json()["configured"] is False


def test_a_refused_client_is_not_saved(client: TestClient) -> None:
    oauth = FakeGoogleOAuth(test_outcome="invalid")
    install(client, oauth)
    refused = client.put(
        CLIENT_URL,
        json={"client_id": CLIENT_ID, "client_secret": "wrong", "redirect_uri": REDIRECT_URI},
    )
    assert refused.status_code == 422
    assert refused.json()["error"] == "google_client_test_failed"
    assert "wrong" not in refused.text
    assert client.get(CLIENT_URL).json()["configured"] is False


def test_the_redirect_uri_must_be_https_and_the_callback_path(client: TestClient) -> None:
    oauth = FakeGoogleOAuth()
    install(client, oauth)
    for uri in (
        "http://archive.example.com/api/v1/connectors/google/callback",
        "https://archive.example.com/elsewhere",
        "https://archive.example.com/api/v1/connectors/google/callback?next=x",
    ):
        response = client.put(
            CLIENT_URL,
            json={"client_id": CLIENT_ID, "client_secret": "s", "redirect_uri": uri},
        )
        assert response.status_code in {400, 422}, uri
        assert response.json()["error"] == "google_redirect_uri_invalid", uri
    assert oauth.tested == []
    local = client.put(
        CLIENT_URL,
        json={
            "client_id": CLIENT_ID,
            "client_secret": "s",
            "redirect_uri": "http://localhost:8080/api/v1/connectors/google/callback",
        },
    )
    assert local.status_code == 200, local.text


def test_only_root_manages_the_client(user_client_factory: Callable[..., UserClient]) -> None:
    member = user_client_factory()
    install(member.client, FakeGoogleOAuth())
    assert member.client.get(CLIENT_URL).status_code == 403
    assert (
        member.client.put(
            CLIENT_URL,
            json={"client_id": CLIENT_ID, "client_secret": "s", "redirect_uri": REDIRECT_URI},
        ).status_code
        == 403
    )
    assert member.client.delete(CLIENT_URL).status_code == 403


# -- linking ------------------------------------------------------------------------


def test_link_asks_for_offline_access_and_stores_an_encrypted_token(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    member = user_client_factory()
    listing = member.client.get(CONNECTORS).json()
    assert listing == {"google_configured": True, "connections": []}

    assert link(member.client, oauth) == LINKED
    started = oauth.started[-1]
    assert started["scopes"] == LINK_SCOPES
    assert started["extra"]["access_type"] == "offline"
    assert started["extra"]["prompt"] == "consent"
    assert started["extra"]["include_granted_scopes"] == "true"
    # The callback restored the PKCE verifier the flow started with.
    assert oauth.exchanged[-1]["code_verifier"] == started["code_verifier"]

    connections = member.client.get(CONNECTORS).json()["connections"]
    assert len(connections) == 1
    connection = connections[0]
    assert connection["account_label"] == "person@example.com"
    assert connection["status"] == "active"
    assert connection["gmail_enabled"] and connection["calendar_enabled"]
    assert connection["contacts_enabled"]
    assert REFRESH_TOKEN not in member.client.get(CONNECTORS).text
    with owner_engine.connect() as db:
        token = db.execute(
            text("SELECT refresh_token_encrypted FROM connector_connection")
        ).scalar_one()
        identity = db.execute(
            text("SELECT user_id, subject FROM auth_identity WHERE provider = 'google'")
        ).one()
    assert REFRESH_TOKEN not in token
    assert tuple(identity) == (member.user_id, "google-sub-1")

    # A relink of the same Google account keeps its new grant: nothing is revoked.
    state = start_link(member.client)
    assert oauth.started[-1]["extra"]["login_hint"] == "person@example.com"
    assert finish(member.client, state) == LINKED
    assert oauth.revoked == []


def test_the_state_is_single_use_bound_to_the_browser_and_expires(
    client: TestClient, owner_engine: Engine
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    state = start_link(client)
    assert finish(client, state) == LINKED
    # Replayed.
    assert _error(finish(client, state)) == "google_state_invalid"

    # Another browser holds the state but not the binding cookie.
    state = start_link(client)
    client.cookies.delete("apsor_google_oauth", path=CALLBACK_URL)
    assert _error(finish(client, state)) == "google_state_invalid"

    # Expired.
    state = start_link(client)
    with owner_engine.begin() as db:
        db.execute(
            text(
                "UPDATE connector_oauth_state SET expires_at = now() - interval '1 minute' "
                "WHERE consumed_at IS NULL"
            )
        )
    assert _error(finish(client, state)) == "google_state_invalid"
    assert _error(finish(client, "made-up-state")) == "google_state_invalid"
    # Only the first exchange reached Google.
    assert len(oauth.exchanged) == 1


def test_a_nonce_mismatch_or_bad_id_token_links_nothing_and_revokes_the_grant(
    client: TestClient,
) -> None:
    oauth = FakeGoogleOAuth(claims={"nonce": "someone-elses-nonce"})
    configure(client, oauth)
    assert _error(link(client, oauth)) == "google_id_token_invalid"
    assert oauth.revoked == [REFRESH_TOKEN]
    assert client.get(CONNECTORS).json()["connections"] == []

    oauth.claims = {}
    oauth.id_token_valid = False
    assert _error(link(client, oauth)) == "google_id_token_invalid"
    assert client.get(CONNECTORS).json()["connections"] == []


def test_a_google_account_links_to_one_archive_account_only(
    client: TestClient, user_client_factory: Callable[..., UserClient]
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    first = user_client_factory()
    second = user_client_factory()
    assert link(first.client, oauth) == LINKED
    assert _error(link(second.client, oauth)) == "google_account_in_use"
    assert second.client.get(CONNECTORS).json()["connections"] == []
    # The refused grant is handed back; the first account keeps its own.
    assert oauth.revoked == [REFRESH_TOKEN]
    assert first.client.get(CONNECTORS).json()["connections"][0]["status"] == "active"


def test_denied_consent_and_a_missing_session_return_to_connectors(
    client: TestClient, client_factory: Callable[[], TestClient]
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    state = start_link(client)
    location = finish(client, state, error="access_denied")
    assert location.startswith("/connectors?")
    assert _error(location) == "google_access_denied"
    assert oauth.exchanged == []

    # The callback arrives without the session that started the link.
    state = start_link(client)
    client.cookies.delete("apsor_session")
    assert _error(finish(client, state)) in {"google_session_mismatch", "google_state_invalid"}


def test_connections_are_private_to_their_account(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    owner = user_client_factory()
    other = user_client_factory()
    assert link(owner.client, oauth) == LINKED
    assert other.client.get(CONNECTORS).json()["connections"] == []
    assert client.get(CONNECTORS).json()["connections"] == []

    def visible(user_id: int, role: str) -> int:
        with owner_engine.begin() as db:
            db.execute(text("SET LOCAL ROLE apsor_app"))
            db.execute(text("SELECT set_config('app.user_id', :id, true)"), {"id": str(user_id)})
            db.execute(text("SELECT set_config('app.user_role', :role, true)"), {"role": role})
            return int(db.execute(text("SELECT count(*) FROM connector_connection")).scalar_one())

    assert visible(owner.user_id, "user") == 1
    assert visible(other.user_id, "user") == 0
    assert visible(1, "root") == 0


def test_disconnect_removes_the_connection_and_identity_and_revokes(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    member = user_client_factory()
    assert link(member.client, oauth) == LINKED
    removed = member.client.delete(f"{CONNECTORS}/google")
    assert removed.status_code == 204
    assert oauth.revoked == [REFRESH_TOKEN]
    assert member.client.get(CONNECTORS).json()["connections"] == []
    with owner_engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM auth_identity")).scalar_one() == 0
    # Idempotent.
    assert member.client.delete(f"{CONNECTORS}/google").status_code == 204
    # The Google account can now link elsewhere.
    assert link(client, oauth) == LINKED


def test_account_deletion_cascades_the_connection(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    member = user_client_factory()
    assert link(member.client, oauth) == LINKED
    with owner_engine.begin() as db:
        db.execute(text("DELETE FROM app_user WHERE id = :id"), {"id": member.user_id})
        assert db.execute(text("SELECT count(*) FROM connector_connection")).scalar_one() == 0
        assert db.execute(text("SELECT count(*) FROM auth_identity")).scalar_one() == 0


# -- Google sign-in -----------------------------------------------------------------


def test_sign_in_with_a_linked_google_account(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
    client_factory: Callable[[], TestClient],
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    member = user_client_factory()
    assert link(member.client, oauth) == LINKED

    browser = client_factory()
    assert _sign_in_with_google(browser, oauth) == "/"
    # Sign-in asks only who the person is.
    assert oauth.started[-1]["scopes"] == LOGIN_SCOPES
    assert oauth.started[-1]["extra"].get("access_type") == "online"
    me = browser.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["user_id"] == member.user_id


def test_sign_in_refuses_unlinked_disabled_and_root_accounts(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
    client_factory: Callable[[], TestClient],
    owner_engine: Engine,
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    browser = client_factory()
    # No archive account has this Google account: no automatic sign-up.
    assert _sign_in_with_google(browser, oauth) == "/login?google=not_linked"
    assert browser.get("/api/v1/auth/me").status_code == 401

    member = user_client_factory()
    assert link(member.client, oauth) == LINKED
    with owner_engine.begin() as db:
        db.execute(
            text("UPDATE app_user SET is_active = false, disabled_at = now() WHERE id = :id"),
            {"id": member.user_id},
        )
    location = _sign_in_with_google(browser, oauth)
    assert location.startswith("/login?")
    assert _error(location) == "google_account_disabled"
    assert browser.get("/api/v1/auth/me").status_code == 401

    # Root may sign in with Google too, once it has linked its own account.
    root_oauth = FakeGoogleOAuth(subject="google-sub-root", email="root@example.com")
    assert link(client, root_oauth) == LINKED
    root_browser = client_factory()
    assert _sign_in_with_google(root_browser, root_oauth) == "/"
    assert root_browser.get("/api/v1/auth/me").json()["role"] == "root"


def test_sign_in_redirects_stay_inside_the_app(
    anonymous_client: TestClient, client_factory: Callable[[], TestClient]
) -> None:
    oauth = FakeGoogleOAuth()
    install(anonymous_client, oauth)
    # Google is not set up: back to the sign-in page, never elsewhere.
    started = anonymous_client.get(LOGIN_URL, follow_redirects=False)
    assert started.status_code == 302
    assert started.headers["location"] == "/login?google=error&code=google_not_configured"
    for params in (
        {"state": "x", "error": "https://evil.example.com"},
        {"state": "x", "code": "c", "next": "//evil.example.com"},
        {},
    ):
        response = anonymous_client.get(CALLBACK_URL, params=params, follow_redirects=False)
        assert response.status_code == 302
        location = str(response.headers["location"])
        assert location.startswith("/") and not location.startswith("//"), location
        assert "evil" not in location
        assert response.headers["cache-control"] == "no-store"


def test_google_sign_in_is_throttled(
    client: TestClient, client_factory: Callable[[], TestClient]
) -> None:
    oauth = FakeGoogleOAuth()
    configure(client, oauth)
    browser = client_factory()
    install(browser, oauth)
    # One attempt per window per address (the limit is scaled by three).
    browser.app.state.login_throttle = build_login_throttle(  # type: ignore[attr-defined]
        "memory://", limit=1, window_minutes=5
    )
    codes = set()
    for _ in range(5):
        response = browser.get(LOGIN_URL, follow_redirects=False)
        location = str(response.headers["location"])
        if location.startswith("/login"):
            codes.add(_error(location))
            break
    assert codes == {"google_sign_in_throttled"}


# -- migration ----------------------------------------------------------------------


def test_migration_downgrades_and_upgrades(owner_engine: Engine) -> None:
    spec = importlib.util.spec_from_file_location("google_connector_migration", BACKEND / MIGRATION)
    assert spec is not None and spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.down_revision == "e8b3f1a6c2d9"
    tables = (
        "connector_oauth_client",
        "connector_connection",
        "auth_identity",
        "connector_oauth_state",
    )

    def present(connection: object) -> set[str]:
        rows = connection.execute(  # type: ignore[attr-defined]
            text("SELECT tablename FROM pg_tables WHERE tablename = ANY(:names)"),
            {"names": list(tables)},
        )
        return {row[0] for row in rows}

    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                module.downgrade()
                assert present(connection) == set()
                module.upgrade()
                assert present(connection) == set(tables)
                forced = connection.execute(
                    text(
                        "SELECT relname FROM pg_class WHERE relforcerowsecurity "
                        "AND relname = ANY(:names)"
                    ),
                    {"names": list(tables)},
                )
                assert {row[0] for row in forced} == {
                    "connector_oauth_client",
                    "connector_connection",
                }
        finally:
            transaction.rollback()
