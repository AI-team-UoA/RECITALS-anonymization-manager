import pytest
from fastapi.testclient import TestClient

from anonymization_manager import auth
from anonymization_manager.api import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv(auth.ISSUER_ENV, "http://keycloak.test/realms/recitals")
    monkeypatch.delenv(auth.AUTH_DISABLED_ENV, raising=False)
    auth.get_settings.cache_clear()
    yield
    auth.get_settings.cache_clear()


def test_health_returns_ok_without_token() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "auth_disabled": False}


def test_health_reports_disabled_auth(monkeypatch) -> None:
    monkeypatch.setenv(auth.AUTH_DISABLED_ENV, "true")
    auth.get_settings.cache_clear()

    assert client.get("/health").json() == {"status": "ok", "auth_disabled": True}
