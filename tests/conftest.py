from __future__ import annotations

from pathlib import Path

import pytest

from repopilot.config import Settings
from repopilot.web.app import create_app


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        reports_dir=tmp_path / "reports",
        auth_secret="unit-test-secret",
        llm_provider="offline",
        github_api_url="https://api.github.test",
    )


@pytest.fixture
def app(settings: Settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    from fastapi.testclient import TestClient

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth(client):
    response = client.post(
        "/api/auth/register",
        json={"email": "tester@example.com", "password": "password123"},
    )
    assert response.status_code == 201, response.text
    data = response.json()
    return {
        "Authorization": f"Bearer {data['access_token']}",
        "user": data["user"],
        "token": data["access_token"],
    }
