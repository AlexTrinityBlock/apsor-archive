"""The provider-key cipher: Fernet keys, the key file, and the Argon2id passphrase path."""

import asyncio
import base64
import hashlib
import logging
import stat
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from sqlalchemy import Engine, text

from app import bootstrap
from app.infrastructure.config.settings import Settings
from app.infrastructure.database.session import Database
from app.infrastructure.security.secret_cipher import (
    KDF_ITERATIONS,
    KDF_LANES,
    KDF_LENGTH,
    KDF_MEMORY_COST_KIB,
    SALT_BYTES,
    SALT_FILE_NAME,
    SecretCipher,
    SecretCipherError,
    derive_passphrase_key,
    load_or_create_salt,
)
from app.secret_rotation import (
    SECRET_KEY_LOCK_KEY,
    SecretKeyLockTimeoutError,
    SecretKeyMismatchError,
    rotate_stored_secrets,
    secret_key_lock,
)
from tests.conftest import UserClient, app_client

PASSPHRASE = "a long family passphrase for the archive"
PROVIDER_TABLES = (
    "chat_provider_config",
    "embedding_provider_config",
    "web_search_provider_config",
    "web_fetch_provider_config",
)
# The statements docs/security.md gives for a salt that is lost for good.
LOST_SALT_CLEAR_STATEMENTS = (
    *(
        f"UPDATE {table} SET api_key_ciphertext = NULL, api_key_hint = NULL"
        for table in PROVIDER_TABLES
    ),
    "UPDATE mcp_server SET headers_encrypted = NULL, key_hint = NULL",
)


def _with_secret(settings: Settings, value: str | None) -> Settings:
    secret = SecretStr(value) if value is not None else None
    return settings.model_copy(update={"secret_key": secret})


def _legacy_key(passphrase: str) -> bytes:
    """The pre-Argon2id derivation, rebuilt here independently of the app."""
    return base64.urlsafe_b64encode(hashlib.sha256(passphrase.encode("utf-8")).digest())


def _salt_key(settings: Settings, passphrase: str = PASSPHRASE) -> bytes:
    salt = base64.b64decode((settings.data_dir / SALT_FILE_NAME).read_bytes().strip())
    return derive_passphrase_key(passphrase, salt)


def test_fernet_key_setting_is_used_unchanged(settings: Settings) -> None:
    key = Fernet.generate_key()
    cipher = SecretCipher.from_settings(_with_secret(settings, key.decode("ascii")))

    token = cipher.encrypt("sk-fernet")

    assert Fernet(key).decrypt(token.encode("ascii")) == b"sk-fernet"
    assert cipher.has_legacy_keys is False
    assert not (settings.data_dir / SALT_FILE_NAME).exists()
    assert not (settings.data_dir / ".secret_key").exists()


def test_key_file_is_created_once_and_reused(settings: Settings) -> None:
    first = SecretCipher.from_settings(_with_secret(settings, None))
    key_path = settings.data_dir / ".secret_key"
    key = key_path.read_bytes().strip()
    token = first.encrypt("sk-file")

    second = SecretCipher.from_settings(_with_secret(settings, "   "))

    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert Fernet(key).decrypt(token.encode("ascii")) == b"sk-file"
    assert second.decrypt(token) == "sk-file"
    assert second.has_legacy_keys is False
    assert not (settings.data_dir / SALT_FILE_NAME).exists()


def test_passphrase_uses_argon2id_with_a_persistent_salt(settings: Settings) -> None:
    configured = _with_secret(settings, PASSPHRASE)
    first = SecretCipher.from_settings(configured)
    salt_path = settings.data_dir / SALT_FILE_NAME
    salt_text = salt_path.read_bytes()
    token = first.encrypt("sk-passphrase")

    restarted = SecretCipher.from_settings(configured)

    assert stat.S_IMODE(salt_path.stat().st_mode) == 0o600
    assert len(base64.b64decode(salt_text.strip())) == 16
    assert salt_path.read_bytes() == salt_text
    assert restarted.decrypt(token) == "sk-passphrase"
    assert Fernet(_salt_key(settings)).decrypt(token.encode("ascii")) == b"sk-passphrase"
    with pytest.raises(InvalidToken):
        Fernet(_legacy_key(PASSPHRASE)).decrypt(token.encode("ascii"))
    assert list(settings.data_dir.iterdir()) == [salt_path]


def test_kdf_parameters_and_known_answer() -> None:
    # The constants are the documented values; changing any of them changes
    # every derived key and strands the stored secrets.
    assert (KDF_LENGTH, KDF_ITERATIONS, KDF_LANES, KDF_MEMORY_COST_KIB, SALT_BYTES) == (
        32,
        3,
        4,
        2**16,
        16,
    )
    # Generated once with cryptography's Argon2id and cross-checked with
    # argon2-cffi's hash_secret_raw (type ID, same parameters).
    assert (
        derive_passphrase_key("known-answer passphrase", bytes(range(16)))
        == b"0YZrNA4qs7Kx0EMkuJnHtAew9A9h50rHR__8OsHUIro="
    )


def test_salt_differs_between_deployments(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        first, created_first = load_or_create_salt(tmp_path / "one")
    second, _ = load_or_create_salt(tmp_path / "two")
    caplog.clear()
    again, created_again = load_or_create_salt(tmp_path / "one")

    assert first != second
    assert (again, created_first, created_again) == (first, True, False)
    assert caplog.records == []


def test_creating_the_salt_warns_to_restore_the_original(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        cipher = SecretCipher.from_settings(_with_secret(settings, PASSPHRASE))

    assert cipher.created_salt is True
    assert any(
        record.levelno == logging.WARNING
        and "created data/.secret_key_salt; restore the original" in record.getMessage()
        for record in caplog.records
    )
    assert SecretCipher.from_settings(_with_secret(settings, PASSPHRASE)).created_salt is False


def test_corrupt_salt_file_fails_loudly(settings: Settings) -> None:
    (settings.data_dir / SALT_FILE_NAME).write_bytes(b"not base64!\n")

    with pytest.raises(SecretCipherError):
        SecretCipher.from_settings(_with_secret(settings, PASSPHRASE))


def test_wrong_passphrase_cannot_decrypt(settings: Settings) -> None:
    token = SecretCipher.from_settings(_with_secret(settings, PASSPHRASE)).encrypt("sk-x")
    legacy_token = Fernet(_legacy_key(PASSPHRASE)).encrypt(b"sk-old").decode("ascii")

    wrong = SecretCipher.from_settings(_with_secret(settings, "a different passphrase"))

    with pytest.raises(SecretCipherError):
        wrong.decrypt(token)
    with pytest.raises(SecretCipherError):
        wrong.decrypt(legacy_token)
    with pytest.raises(SecretCipherError):
        wrong.rotate(legacy_token)


def test_legacy_ciphertext_decrypts_and_rotates_to_the_argon2id_key(
    settings: Settings,
) -> None:
    legacy_token = Fernet(_legacy_key(PASSPHRASE)).encrypt(b"sk-old").decode("ascii")
    cipher = SecretCipher.from_settings(_with_secret(settings, PASSPHRASE))

    assert cipher.has_legacy_keys is True
    assert cipher.decrypt(legacy_token) == "sk-old"
    rotated = cipher.rotate(legacy_token)

    assert rotated is not None
    assert Fernet(_salt_key(settings)).decrypt(rotated.encode("ascii")) == b"sk-old"
    with pytest.raises(InvalidToken):
        Fernet(_legacy_key(PASSPHRASE)).decrypt(rotated.encode("ascii"))
    assert cipher.rotate(rotated) is None


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _insert_legacy_rows(
    engine: Engine,
    *,
    owner_id: int,
    provider_token: str,
    mcp_token: str,
    stranger_token: str,
) -> tuple[int, int, int]:
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('app.user_role', 'root', true)"))
        provider_id = connection.execute(
            text(
                "INSERT INTO web_search_provider_config ("
                "provider, label, base_url, api_key_ciphertext, is_active, priority"
                ") VALUES ('tavily', 'Search', 'https://search.example.com', :token, true, 0) "
                "RETURNING id"
            ),
            {"token": provider_token},
        ).scalar_one()
        connection.execute(
            text("SELECT set_config('app.user_id', :uid, true)"), {"uid": str(owner_id)}
        )
        mcp_ids = [
            connection.execute(
                text(
                    "INSERT INTO mcp_server ("
                    "user_id, slug, display_name, url, auth_kind, headers_encrypted, "
                    "protocol_era, protocol_version"
                    ") VALUES (:uid, :slug, 'Notes', 'https://mcp.example.com/mcp', "
                    "'bearer', :token, 'modern', '2025-06-18') RETURNING id"
                ),
                {"uid": owner_id, "slug": slug, "token": token},
            ).scalar_one()
            for slug, token in (("notes", mcp_token), ("stranger", stranger_token))
        ]
    return int(provider_id), int(mcp_ids[0]), int(mcp_ids[1])


def _stored(engine: Engine, table: str, column: str, row_id: int) -> str:
    with engine.connect() as connection:
        return str(
            connection.execute(
                text(f"SELECT {column} FROM {table} WHERE id = :id"),  # nosec B608 - test-fixed names
                {"id": row_id},
            ).scalar_one()
        )


def test_startup_rotates_every_legacy_ciphertext_once(
    settings: Settings,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    member = user_client_factory()
    legacy = Fernet(_legacy_key(PASSPHRASE))
    provider_token = legacy.encrypt(b"sk-provider").decode("ascii")
    mcp_token = legacy.encrypt(b'{"Authorization": "Bearer x"}').decode("ascii")
    stranger_token = Fernet(Fernet.generate_key()).encrypt(b"other").decode("ascii")
    provider_id, mcp_id, stranger_id = _insert_legacy_rows(
        owner_engine,
        owner_id=member.user_id,
        provider_token=provider_token,
        mcp_token=mcp_token,
        stranger_token=stranger_token,
    )
    configured = _with_secret(settings, PASSPHRASE)
    # The real upgrade: no salt file yet, legacy rows, and one stale row that
    # no key decrypts (saved under some earlier APSOR_SECRET_KEY).
    assert not (configured.data_dir / SALT_FILE_NAME).exists()

    # The app configures logging at startup, so capture the rotation logger
    # with a handler of its own rather than through caplog.
    rotation_logger = logging.getLogger("app.secret_rotation")
    capture = _Capture()
    rotation_logger.addHandler(capture)
    try:
        with app_client(configured) as test_client:
            cipher = test_client.app.state.secret_cipher
            assert cipher.decrypt(provider_token) == "sk-provider"
    finally:
        rotation_logger.removeHandler(capture)

    messages = [record.getMessage() for record in capture.records]
    assert any("rotated=2" in message for message in messages)
    assert any(
        record.levelno == logging.ERROR and "undecryptable=1" in record.getMessage()
        for record in capture.records
    )
    for token in (provider_token, mcp_token, stranger_token):
        assert all(token not in message for message in messages)
    assert (configured.data_dir / SALT_FILE_NAME).is_file()

    new_key = Fernet(_salt_key(configured))
    stored_provider = _stored(
        owner_engine, "web_search_provider_config", "api_key_ciphertext", provider_id
    )
    stored_mcp = _stored(owner_engine, "mcp_server", "headers_encrypted", mcp_id)
    assert new_key.decrypt(stored_provider.encode("ascii")) == b"sk-provider"
    assert new_key.decrypt(stored_mcp.encode("ascii")) == b'{"Authorization": "Bearer x"}'
    for value in (stored_provider, stored_mcp):
        with pytest.raises(InvalidToken):
            legacy.decrypt(value.encode("ascii"))
    assert _stored(owner_engine, "mcp_server", "headers_encrypted", stranger_id) == stranger_token

    async def rerun() -> tuple[int, int]:
        database = Database(configured.database_url)
        try:
            report = await rotate_stored_secrets(database, SecretCipher.from_settings(configured))
        finally:
            await database.dispose()
        return report.rotated, report.undecryptable

    assert asyncio.run(rerun()) == (0, 1)
    assert (
        _stored(owner_engine, "web_search_provider_config", "api_key_ciphertext", provider_id)
        == stored_provider
    )


def test_lost_salt_stops_every_start_until_the_salt_is_restored(
    settings: Settings,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    member = user_client_factory()
    configured = _with_secret(settings, PASSPHRASE)
    original = SecretCipher.from_settings(configured)
    provider_token = original.encrypt("sk-saved")
    ids = _insert_legacy_rows(
        owner_engine,
        owner_id=member.user_id,
        provider_token=provider_token,
        mcp_token=original.encrypt("{}"),
        stranger_token=original.encrypt("{}"),
    )
    salt_path = configured.data_dir / SALT_FILE_NAME
    original_salt = salt_path.read_bytes()
    columns = [
        ("web_search_provider_config", "api_key_ciphertext"),
        ("mcp_server", "headers_encrypted"),
        ("mcp_server", "headers_encrypted"),
    ]

    def snapshot() -> list[str]:
        return [
            _stored(owner_engine, table, column, row_id)
            for (table, column), row_id in zip(columns, ids, strict=True)
        ]

    before = snapshot()
    # The operator restored the database but not the salt file.
    salt_path.unlink()

    for _ in range(2):  # a restart (restart: unless-stopped) stops again
        with pytest.raises(SecretKeyMismatchError) as raised, app_client(configured):
            pass
        assert not salt_path.exists()
        assert snapshot() == before

    message = str(raised.value)
    assert "APSOR_SECRET_KEY" in message
    assert ".secret_key_salt" in message
    assert "any of the 3 stored secret(s)" in message
    assert provider_token not in message
    assert PASSPHRASE not in message
    assert "docs/security.md#provider-key-encryption" in message

    salt_path.write_bytes(original_salt)
    with app_client(configured) as test_client:
        assert test_client.app.state.secret_cipher.decrypt(provider_token) == "sk-saved"
    assert snapshot() == before

    # The salt is lost for good: the documented way out clears every stored
    # key, after which a start with a new salt succeeds.
    salt_path.unlink()
    with owner_engine.begin() as connection:
        for statement in LOST_SALT_CLEAR_STATEMENTS:
            connection.execute(text(statement))
    with app_client(configured) as test_client:
        cipher = test_client.app.state.secret_cipher
        assert cipher.decrypt(cipher.encrypt("sk-new")) == "sk-new"
    assert salt_path.is_file()
    assert salt_path.read_bytes() != original_salt
    with owner_engine.connect() as connection:
        for table in PROVIDER_TABLES:
            assert (
                connection.execute(
                    text(  # nosec B608 - fixed test table names
                        f"SELECT count(*) FROM {table} WHERE api_key_ciphertext IS NOT NULL "
                        "OR api_key_hint IS NOT NULL"
                    )
                ).scalar_one()
                == 0
            )
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM mcp_server WHERE headers_encrypted IS NOT NULL "
                    "OR key_hint IS NOT NULL"
                )
            ).scalar_one()
            == 0
        )


def test_concurrent_starts_both_stop_on_a_lost_salt(
    settings: Settings,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    member = user_client_factory()
    configured = _with_secret(settings, PASSPHRASE)
    original = SecretCipher.from_settings(configured)
    _insert_legacy_rows(
        owner_engine,
        owner_id=member.user_id,
        provider_token=original.encrypt("sk-saved"),
        mcp_token=original.encrypt("{}"),
        stranger_token=original.encrypt("{}"),
    )
    salt_path = configured.data_dir / SALT_FILE_NAME
    salt_path.unlink()
    barrier = threading.Barrier(2)
    outcomes: list[BaseException | None] = [None, None]

    def start(index: int) -> None:
        async def run() -> None:
            database = Database(configured.database_url)
            try:
                state = type("State", (), {"db": database})()
                barrier.wait()
                await bootstrap.open_secret_cipher(state, configured)  # type: ignore[arg-type]
            finally:
                await database.dispose()

        try:
            asyncio.run(run())
        except BaseException as exc:
            outcomes[index] = exc

    threads = [threading.Thread(target=start, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)

    assert all(isinstance(outcome, SecretKeyMismatchError) for outcome in outcomes), outcomes
    assert not salt_path.exists()
    assert [path for path in configured.data_dir.iterdir() if SALT_FILE_NAME in path.name] == []


def test_secret_key_lock_wait_is_bounded(settings: Settings, owner_engine: Engine) -> None:
    async def wait_for_lock() -> None:
        database = Database(settings.database_url)
        try:
            async with secret_key_lock(database, timeout_seconds=1):
                pass
        finally:
            await database.dispose()

    with owner_engine.connect() as holder:
        holder.execute(text("SELECT pg_advisory_lock(:key)"), {"key": SECRET_KEY_LOCK_KEY})
        try:
            with pytest.raises(SecretKeyLockTimeoutError, match="Timed out after 1s"):
                asyncio.run(wait_for_lock())
        finally:
            holder.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": SECRET_KEY_LOCK_KEY})
            holder.commit()

    asyncio.run(wait_for_lock())


def test_rotation_failure_logs_only_the_exception_type(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def failing(*_: object) -> None:
        raise RuntimeError("[parameters: ('gAAAAAsecret-ciphertext', 1)]")

    monkeypatch.setattr(bootstrap, "rotate_stored_secrets", failing)
    cipher = SecretCipher(Fernet.generate_key())
    state = type("State", (), {"db": None})()

    with caplog.at_level(logging.DEBUG):
        asyncio.run(bootstrap._rotate_legacy_secrets(state, cipher))  # type: ignore[arg-type]
    records = [record for record in caplog.records if record.name == "app.bootstrap"]

    assert [record.getMessage() for record in records] == [
        "secret key rotation failed error=RuntimeError; legacy ciphertexts still decrypt"
    ]
    assert all(record.exc_info is None for record in records)
