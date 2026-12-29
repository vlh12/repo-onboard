import logging
import sqlite3
from concurrent.futures import Future
from dataclasses import asdict
from threading import BoundedSemaphore, Lock
from typing import Any, Protocol

from typing_extensions import TypedDict

from repo_onboard.domain.analyzer import analyze
from repo_onboard.domain.architecture import ArchitectureContext, build_context
from repo_onboard.domain.models import Snapshot
from repo_onboard.integrations.git_reference import GitReference
from repo_onboard.integrations.github import RepositoryError, RepositoryRef
from repo_onboard.integrations.native_git import NativeGit
from repo_onboard.integrations.ollama import OllamaClient
from repo_onboard.storage.cache import ReportCache

LOGGER = logging.getLogger("repo_onboard.service")
MAX_PREVIEW_CHARS = 24_000


class RepositorySource(Protocol):
    def snapshot(self, ref: RepositoryRef) -> Snapshot: ...


class AnalysisResult(TypedDict):
    report: dict[str, Any]
    cached: bool


class AnalysisBusy(Exception):
    """Every repository analysis slot is occupied."""


class AnalysisService:
    def __init__(self, source: RepositorySource, cache: ReportCache, native_git: NativeGit | None = None) -> None:
        self.source = source
        self.cache = cache
        self.native_git = native_git or NativeGit()
        self.slots = BoundedSemaphore(2)
        self.architecture_lock = Lock()
        self.active_architecture: tuple[str, Future[dict]] | None = None

    def analyze_repository(self, url: str, *, refresh: bool) -> AnalysisResult:
        ref = GitReference.parse(url)
        result, cached = self._repository(ref, refresh=refresh)
        return {"report": result["report"], "cached": cached}

    def _cached(self, key: str) -> dict | None:
        try:
            return self.cache.get(key)
        except (sqlite3.Error, ValueError):
            LOGGER.warning("cache.read_failed", exc_info=True)
            return None

    def _save(self, key: str, result: dict) -> None:
        try:
            self.cache.put(key, result)
        except sqlite3.Error:
            LOGGER.warning("cache.write_failed", exc_info=True)

    def _repository(self, ref: GitReference, *, refresh: bool) -> tuple[dict, bool]:
        key = ref.cache_id
        if not refresh:
            cached = self._cached(key)
            if cached is not None:
                return cached, True
        if not self.slots.acquire(blocking=False):
            raise AnalysisBusy
        try:
            if ref.github is None:
                snapshot = self.native_git.snapshot(ref)
            else:
                try:
                    snapshot = self.source.snapshot(ref.github)
                except RepositoryError as exc:
                    if exc.status not in {404, 502, 503}:
                        raise
                    try:
                        snapshot = self.native_git.snapshot(ref)
                    except RepositoryError:
                        raise exc from None
            report = analyze(snapshot)
            result = {
                "report": asdict(report) | {"source_url": ref.source_url, "source_style": ref.source_style},
                "context": build_context(snapshot, report).model_dump(mode="json"),
            }
            if ref.source_url is None:
                result["previews"] = {
                    source.path: {"text": source.text[:MAX_PREVIEW_CHARS], "truncated": len(source.text) > MAX_PREVIEW_CHARS}
                    for source in snapshot.files
                }
            self._save(key, result)
            return result, False
        finally:
            self.slots.release()

    def architecture(
        self, ollama: OllamaClient, url: str | None, commit: str | None,
        demo: Snapshot | None, *, refresh: bool,
    ) -> dict:
        if demo is not None:
            context = build_context(demo, analyze(demo))
            key = f"architecture:v1:{ollama.model}:demo"
        else:
            ref = GitReference.parse(url or "")
            key = f"architecture:v2:{ollama.model}:{ref.cache_id}:{commit}"
            if not refresh and (cached := self._cached(key)) is not None:
                return {"architecture": cached, "cached": True}
            repository, _ = self._repository(ref, refresh=False)
            context = ArchitectureContext.model_validate(repository["context"])
            if context.commit != commit:
                raise RepositoryError("The repository report is out of date. Refresh it before generating architecture.", 409)
        with self.architecture_lock:
            if not refresh and (cached := self._cached(key)) is not None:
                return {"architecture": cached, "cached": True}
            active = self.active_architecture
            if active is None:
                pending: Future[dict] = Future()
                self.active_architecture = (key, pending)
            elif active[0] != key:
                raise AnalysisBusy("Ollama is generating another architecture. Try again when it finishes.")
            else:
                pending = active[1]
        if active is not None:
            return {"architecture": pending.result(), "cached": False}
        try:
            result = ollama.generate(context)
            self._save(key, result)
            pending.set_result(result)
            return {"architecture": result, "cached": False}
        except Exception as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self.architecture_lock:
                self.active_architecture = None

    def preview(self, url: str, commit: str, path: str) -> dict:
        ref = GitReference.parse(url)
        if ref.source_url is not None:
            raise RepositoryError("Open the file in the repository host using its source link.", 422)
        repository, _ = self._repository(ref, refresh=False)
        if repository["report"]["commit"] != commit:
            raise RepositoryError("The repository changed. Refresh the report before opening its source.", 409)
        preview = repository.get("previews", {}).get(path)
        if preview is None:
            raise RepositoryError("This file is outside the analyzed snapshot.", 404)
        return {"path": path, **preview}
