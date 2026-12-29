import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv


@dataclass(frozen=True, slots=True)
class Settings:
    data_dir: Path
    cache_ttl_seconds: int
    log_level: str
    github_token: str | None = field(repr=False)
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3:4b"
    ollama_timeout: int = 180

    @classmethod
    def from_environment(cls) -> "Settings":
        load_dotenv(Path.cwd() / ".env")
        level = os.environ.get("REPO_ONBOARD_LOG_LEVEL", "INFO").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("REPO_ONBOARD_LOG_LEVEL must be a standard logging level.")
        try:
            ttl = int(os.environ.get("REPO_ONBOARD_CACHE_TTL_SECONDS", "600"))
        except ValueError as exc:
            raise ValueError("REPO_ONBOARD_CACHE_TTL_SECONDS must be an integer.") from exc
        if not 0 <= ttl <= 86400:
            raise ValueError("REPO_ONBOARD_CACHE_TTL_SECONDS must be between 0 and 86400.")
        ollama_url = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip().rstrip("/")
        url = urlsplit(ollama_url)
        if (url.scheme not in {"http", "https"} or url.hostname not in {"127.0.0.1", "localhost", "::1"}
                or url.username or url.password or url.path or url.query or url.fragment):
            raise ValueError("OLLAMA_BASE_URL must point to a loopback Ollama server.")
        model = os.environ.get("OLLAMA_MODEL", "qwen3:4b").strip()
        if not model:
            raise ValueError("OLLAMA_MODEL must name an installed chat model.")
        try:
            timeout = int(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "180"))
        except ValueError as exc:
            raise ValueError("OLLAMA_TIMEOUT_SECONDS must be an integer.") from exc
        if not 5 <= timeout <= 600:
            raise ValueError("OLLAMA_TIMEOUT_SECONDS must be between 5 and 600.")
        return cls(
            Path(os.environ.get("REPO_ONBOARD_DATA_DIR", ".data")),
            ttl,
            level,
            os.environ.get("GITHUB_TOKEN", "").strip() or None,
            ollama_url, model, timeout,
        )
