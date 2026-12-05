"""New accounts name the deployment's primary chat endpoint and nothing else."""

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text


def _insert_chat_endpoint(engine: Engine, *, model: str) -> int:
    """Insert an active primary chat row as root (the table is forced-RLS)."""
    with engine.begin() as connection:
        connection.execute(
            text("SELECT set_config('app.user_role', 'root', true)")
        )
        row = connection.execute(
            text(
                "INSERT INTO chat_provider_config ("
                "provider, label, model, base_url, is_active, priority"
                ") VALUES ("
                "'deepseek', 'Deployment default', :model, "
                "'https://api.deepseek.com', true, 0"
                ") RETURNING id"
            ),
            {"model": model},
        ).one()
    return int(row.id)


def _assignment(engine: Engine, user_id: int) -> tuple[int | None, int | None]:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT chat_provider_config_id, aux_provider_config_id "
                "FROM app_user WHERE id = :user_id"
            ),
            {"user_id": user_id},
        ).one()
    return row.chat_provider_config_id, row.aux_provider_config_id


def _assignment_columns(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        return {
            str(name)
            for name in connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'app_user'"
                )
            ).scalars()
        }


def test_new_account_inherits_the_primary_endpoint(
    client: TestClient, owner_engine: Engine
) -> None:
    endpoint_id = _insert_chat_endpoint(owner_engine, model="deepseek-v4-pro")

    response = client.post(
        "/api/v1/accounts",
        json={"username": "newmate", "display_name": "New Mate"},
    )
    assert response.status_code == 201, response.text
    user_id = int(response.json()["user"]["user_id"])

    endpoint, aux_endpoint = _assignment(owner_engine, user_id)
    assert endpoint == endpoint_id
    # The auxiliary slot stays NULL, so it inherits the primary endpoint.
    assert aux_endpoint is None
    # An account has no model or effort of its own to fill in.
    assert not {"chat_model", "chat_reasoning_effort", "aux_model"} & _assignment_columns(
        owner_engine
    )


def test_new_account_stays_unassigned_without_an_endpoint(
    client: TestClient, owner_engine: Engine
) -> None:
    response = client.post(
        "/api/v1/accounts",
        json={"username": "lonely", "display_name": "Lonely"},
    )
    assert response.status_code == 201, response.text
    user_id = int(response.json()["user"]["user_id"])

    assert _assignment(owner_engine, user_id) == (None, None)


def test_account_creation_rejects_model_fields(client: TestClient) -> None:
    response = client.post(
        "/api/v1/accounts",
        json={"username": "typist", "display_name": "Typist", "chat_model": "x"},
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_request"
