import json
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from repo_onboard.config import Settings
from repo_onboard.domain.analyzer import analyze
from repo_onboard.domain.models import Snapshot, SourceFile
from repo_onboard.integrations.github import GitHubClient, RepositoryError
from repo_onboard.integrations.git_reference import HASH_PATTERN
from repo_onboard.integrations.ollama import OllamaClient, OllamaError
from repo_onboard.service import AnalysisBusy, AnalysisResult, AnalysisService, RepositorySource
from repo_onboard.storage.cache import ReportCache

LOGGER = logging.getLogger("repo_onboard")
STATIC = Path(__file__).with_name("static")
DEMO = Path(__file__).resolve().parents[1] / "examples" / "complaints"
MAX_REQUEST_BYTES = 4096
RepositoryAddress = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
CommitId = Annotated[str, StringConstraints(pattern=HASH_PATTERN)]


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_url: RepositoryAddress
    refresh: StrictBool = False


class ArchitectureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_url: RepositoryAddress | None = None
    commit: CommitId | None = None
    refresh: StrictBool = False


class SourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_url: RepositoryAddress
    commit: CommitId
    path: Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = {
            "time": self.formatTime(record),
            "level": record.levelname,
            "event": record.getMessage(),
            **getattr(record, "fields", {}),
        }
        if record.exc_info:
            fields["exception"] = self.formatException(record.exc_info)
        return json.dumps(fields, ensure_ascii=False)


def configure_logging(level: str) -> None:
    if not LOGGER.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        LOGGER.addHandler(handler)
    LOGGER.setLevel(level)
    LOGGER.propagate = False


def demo_snapshot() -> Snapshot:
    files = tuple(
        SourceFile(path.name, path.read_text(encoding="utf-8"))
        for path in sorted(DEMO.iterdir())
        if path.suffix in {".py", ".md"}
    )
    return Snapshot("Example / Complaint intake", None, "A small FastAPI complaint intake service.", files)


def create_app(
    settings: Settings | None = None, github: RepositorySource | None = None, ollama: OllamaClient | None = None
) -> FastAPI:
    settings = settings or Settings.from_environment()
    configure_logging(settings.log_level)
    github = github if github is not None else GitHubClient(settings.github_token)
    cache = ReportCache(settings.data_dir / "reports.sqlite3", settings.cache_ttl_seconds)
    service = AnalysisService(github, cache)
    ollama = ollama or OllamaClient(settings.ollama_url, settings.ollama_model, settings.ollama_timeout)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await run_in_threadpool(cache.initialize)
        yield

    app = FastAPI(title="Repo Onboard", version="0.1.0", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def record_request(request: Request, call_next):
        request_id = uuid4().hex
        started = time.monotonic()
        if request.method == "POST" and request.url.path in {"/api/analyze", "/api/architecture", "/api/source"}:
            origin = request.headers.get("origin")
            if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
                return JSONResponse({"detail": "Open the local app to analyze repositories."}, status_code=403)
            length = request.headers.get("content-length")
            if length is None or not length.isascii() or not length.isdecimal():
                return JSONResponse({"detail": "A valid Content-Length header is required."}, status_code=411)
            if len(length) > 10 or int(length) > MAX_REQUEST_BYTES:
                return JSONResponse({"detail": "Request body exceeds 4 KB."}, status_code=413)
            if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                return JSONResponse({"detail": "Send the request as application/json."}, status_code=415)
        try:
            response = await call_next(request)
        except Exception:
            LOGGER.exception("request.failed", extra={"fields": {"request_id": request_id}})
            response = JSONResponse({"detail": "The server could not complete the request."}, status_code=500)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        LOGGER.info("request.completed", extra={"fields": {
            "request_id": request_id, "method": request.method, "path": request.url.path,
            "status": response.status_code, "duration_ms": round((time.monotonic() - started) * 1000),
        }})
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, _: RequestValidationError):
        detail = (
            "Provide a repository address and report commit, or omit both for the example."
            if request.url.path == "/api/architecture"
            else "Provide a valid repository address and request fields."
        )
        return JSONResponse({"detail": detail}, status_code=422)

    @app.get("/", include_in_schema=False)
    def home() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/demo")
    def demo():
        return {"report": asdict(analyze(demo_snapshot())), "cached": False}

    @app.get("/api/demo/source/{filename}", include_in_schema=False)
    def demo_source(filename: str):
        source = next((file for file in demo_snapshot().files if file.path == filename), None)
        if source is None:
            raise HTTPException(404, "Demo source file not found.")
        return {"path": source.path, "text": source.text}

    @app.post("/api/analyze")
    def analyze_repository(body: AnalyzeRequest) -> AnalysisResult:
        try:
            return service.analyze_repository(body.repository_url, refresh=body.refresh)
        except AnalysisBusy as exc:
            raise HTTPException(
                503, "The analyzer is busy. Try again shortly.", headers={"Retry-After": "5"},
            ) from exc
        except RepositoryError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.post("/api/architecture")
    def generate_architecture(body: ArchitectureRequest):
        if (body.repository_url is None) != (body.commit is None):
            raise HTTPException(422, "Provide both the repository URL and commit, or omit both for the example.")
        try:
            return service.architecture(
                ollama, body.repository_url, body.commit,
                demo_snapshot() if body.repository_url is None else None, refresh=body.refresh,
            )
        except AnalysisBusy as exc:
            raise HTTPException(
                503, str(exc) or "Repository analysis is busy. Try again shortly.",
                headers={"Retry-After": "5"},
            ) from exc
        except (OllamaError, RepositoryError) as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.post("/api/source")
    def repository_source(body: SourceRequest):
        try:
            return service.preview(body.repository_url, body.commit, body.path)
        except AnalysisBusy as exc:
            raise HTTPException(503, "The repository reader is busy. Try again shortly.") from exc
        except RepositoryError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    return app
