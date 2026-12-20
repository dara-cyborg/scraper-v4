from httpx import ASGITransport, AsyncClient

from app.main import app


async def test_hub_starts_without_exposing_api_docs(monkeypatch, tmp_path):
    monkeypatch.setenv("HUB_PORT", "8000")
    monkeypatch.setenv("HUB_ALLOWED_ORIGINS", "http://localhost:8000")
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HUB_AUTH_TOKEN", "test-only")
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost:8000"
        ) as client:
            response = await client.get(
                "/openapi.json",
                headers={"Origin": "http://localhost:8000", "X-Hub-Token": "test-only"},
            )
            assert response.status_code == 404
            assert response.json() == {
                "schema_version": 1,
                "error": {"code": "NOT_FOUND", "message": "Request failed", "detail": {}},
            }
