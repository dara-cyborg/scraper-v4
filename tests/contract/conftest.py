import pytest
from httpx import ASGITransport, AsyncClient

from app.core.clock import FakeClock
from app.main import app

BASE = "http://127.0.0.1:8000"
ATTACH = "/api/v1/streams:attach"
COMMENTS = "/api/v1/events/comments"


@pytest.fixture
async def client(monkeypatch, tmp_path):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HUB_AUTH_TOKEN", "synthetic")
    monkeypatch.setenv("HUB_ALLOWED_ORIGINS", BASE)
    monkeypatch.setenv("HUB_PORT", "8000")
    monkeypatch.setattr("app.main.SystemClock", lambda: FakeClock(50))
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url=BASE,
            headers={"Origin": BASE, "X-Hub-Token": "synthetic"},
        ) as client:
            yield client
