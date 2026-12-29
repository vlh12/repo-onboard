from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient

from repo_onboard.config import Settings
from repo_onboard.domain.models import Snapshot
from repo_onboard.integrations.github import RepositoryError
from repo_onboard.web.app import create_app, demo_snapshot


class StubGitHub:
    def __init__(self):
        self.calls = 0

    def snapshot(self, ref):
        self.calls += 1
        if ref.name == "unavailable":
            raise RepositoryError("GitHub is unavailable.", 502)
        return Snapshot(ref.slug, "a" * 40, None, demo_snapshot().files)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@asynccontextmanager
async def client_for(app):
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            yield client


@pytest.mark.anyio
async def test_demo_traces_source_and_serves_ui(tmp_path):
    app = create_app(Settings(tmp_path, 600, "WARNING", None), StubGitHub())
    async with client_for(app) as client:
        assert (await client.get("/api/health")).json() == {"status": "ok"}
        assert "Repo Onboard" in (await client.get("/")).text
        assert (await client.get("/static/app.js")).status_code == 200
        response = await client.get("/api/demo")
        endpoint = next(item for item in response.json()["report"]["endpoints"] if item["method"] == "POST")
        assert endpoint["path"] == "/api/complaints"
        assert [step["symbol"] for step in endpoint["steps"]] == [
            "routes.create_complaint", "service.source_channel", "service.record_complaint", "storage.save_record"
        ]
        assert (await client.get("/api/demo/source/routes.py")).status_code == 200
        assert (await client.get("/api/demo/source/unknown.py")).status_code == 404


@pytest.mark.anyio
async def test_analysis_cache_refresh_and_errors(tmp_path):
    github = StubGitHub()
    app = create_app(Settings(tmp_path, 600, "WARNING", None), github)
    async with client_for(app) as client:
        payload = {"repository_url": "https://github.com/owner/repo"}
        response = await client.post("/api/analyze", json=payload)
        assert response.json()["cached"] is False
        assert response.headers["X-Request-ID"]
        assert (await client.post("/api/analyze", json=payload)).json()["cached"] is True
        assert github.calls == 1
        assert (await client.post("/api/analyze", json={**payload, "refresh": True})).json()["cached"] is False
        assert github.calls == 2
        assert (await client.post("/api/analyze", json={"repository_url": "https://example.com"})).status_code == 422
        assert (await client.post("/api/analyze", json={"repository_url": "https://github.com/o/unavailable"})).status_code == 502
        assert (await client.post("/api/analyze", content="x" * 4097)).status_code == 413


@pytest.mark.anyio
async def test_architecture_uses_snapshot_context_and_caches_model_result(tmp_path):
    class StubOllama:
        model = "local-test"

        def __init__(self):
            self.calls = 0

        def generate(self, context):
            self.calls += 1
            assert context.observed_relationships
            assert any(file.path == "routes.py" for file in context.files)
            return {"overview": "Test architecture", "model": self.model}

    github = StubGitHub()
    ollama = StubOllama()
    app = create_app(Settings(tmp_path, 600, "WARNING", None), github, ollama)
    async with client_for(app) as client:
        url = {"repository_url": "https://github.com/owner/repo"}
        report = (await client.post("/api/analyze", json=url)).json()["report"]
        payload = url | {"commit": report["commit"]}
        first = await client.post("/api/architecture", json=payload)
        assert first.json() == {"architecture": {"overview": "Test architecture", "model": "local-test"}, "cached": False}
        assert (await client.post("/api/architecture", json=payload)).json()["cached"] is True
        assert github.calls == ollama.calls == 1
        assert (await client.post("/api/architecture", json=url)).status_code == 422
        assert (await client.post("/api/architecture", json=url | {"commit": "b" * 40})).status_code == 409
