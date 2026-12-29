from collections import defaultdict, deque
from pathlib import PurePosixPath

MAX_FILE_BYTES = 120_000
MAX_SOURCE_FILES = 36

IGNORED_DIRS = {
    ".git", ".venv", "venv", "node_modules", "vendor", "build", "dist", "target",
    "__pycache__", ".terraform", ".next", ".cache", "coverage",
}
PRIVATE_SUFFIXES = {".key", ".pem", ".p12", ".pfx", ".keystore", ".jks"}
BINARY_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".woff", ".woff2",
    ".ttf", ".zip", ".tar", ".gz", ".7z", ".rar", ".exe", ".dll", ".so", ".jar",
    ".class", ".sqlite", ".db", ".mp3", ".mp4", ".wav", ".bin", ".xlsx", ".docx",
}
MANIFESTS = {
    "pyproject.toml", "requirements.txt", "package.json", "go.mod", "cargo.toml",
    "pom.xml", "build.gradle", "build.gradle.kts", "gemfile", "composer.json",
    "deno.json", "mix.exs", "project.toml", "rebar.config", "pubspec.yaml",
    "package.swift", "cmakelists.txt", "makefile", "justfile", "meson.build",
}
SKIP_FILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "uv.lock",
    "poetry.lock", "cargo.lock", "go.sum", "composer.lock", "gemfile.lock",
    ".npmrc", ".netrc", ".pypirc", "id_rsa", "id_ed25519", "htpasswd",
}


def eligible_path(path: str) -> bool:
    if not path or "\\" in path or any(ord(char) < 32 for char in path):
        return False
    parts = path.lower().split("/")
    leaf = PurePosixPath(parts[-1])
    if any(part in IGNORED_DIRS or part in {"", ".", ".."} for part in parts):
        return False
    if leaf.name.startswith(".env") or leaf.name in SKIP_FILES:
        return False
    return leaf.suffix not in PRIVATE_SUFFIXES | BINARY_SUFFIXES


def file_role(path: str) -> str:
    lowered = path.lower()
    parts = PurePosixPath(lowered).parts
    leaf = PurePosixPath(parts[-1])
    if leaf.name.startswith("readme") and len(parts) <= 2:
        return "readme"
    if leaf.name in MANIFESTS or leaf.suffix in {".csproj", ".fsproj", ".sln", ".cabal"}:
        return "manifest"
    if leaf.stem in {"main", "app", "asgi", "index", "server", "manage"} or leaf.stem.endswith("application"):
        return "entry"
    if any(part in {"test", "tests", "spec", "specs", "__tests__"} for part in parts):
        return "tests"
    if any(part in {"controller", "controllers", "router", "routers", "routes", "endpoints", "api"} for part in parts):
        return "interface"
    if any(part in {"service", "services", "domain", "core", "logic", "usecases"} for part in parts):
        return "logic"
    if leaf.suffix == ".sql" or any(part in {
        "database", "db", "models", "data", "repository", "repositories", "migrations", "storage",
    } for part in parts):
        return "data"
    if leaf.suffix in {".html", ".css", ".vue", ".svelte", ".tsx", ".jsx"} or any(
        part in {"frontend", "web", "ui", "templates", "views"} for part in parts
    ):
        return "interface"
    if leaf.suffix in {".tf", ".tfvars", ".yaml", ".yml", ".toml", ".ini", ".properties"} or any(
        part in {"infra", "infrastructure", "deployment", "deploy", "helm", "k8s"} for part in parts
    ):
        return "platform"
    if leaf.suffix in {".md", ".rst", ".txt", ".adoc"}:
        return "docs"
    return "source"


def prioritized_paths(paths) -> list[str]:
    buckets: dict[str, deque[str]] = defaultdict(deque)
    for path in sorted(dict.fromkeys(paths), key=lambda name: (name.count("/"), name.casefold(), name)):
        buckets[file_role(path)].append(path)
    order = ("readme", "manifest", "entry", "interface", "logic", "data", "platform", "source", "docs", "tests")
    selected: list[str] = []
    while any(buckets.values()):
        for role in order:
            if buckets[role]:
                selected.append(buckets[role].popleft())
    return selected


def decode_source(data: bytes) -> str | None:
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            result = data.decode("utf-16")
        else:
            result = data.decode("utf-8-sig")
    except UnicodeError:
        return None
    if "\0" in result:
        return None
    return result
