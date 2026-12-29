import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit
from urllib.request import url2pathname

from .github import RepositoryError, RepositoryRef

SCP = re.compile(r"(?P<user>[A-Za-z0-9_.-]+)@(?P<host>\[[a-fA-F0-9:]+\]|[A-Za-z0-9.-]+):(?P<path>[^?\x23]+)")
HASH_PATTERN = r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$"


@dataclass(frozen=True, slots=True)
class GitReference:
    locator: str
    display: str
    cache_id: str
    local: bool = False
    github: RepositoryRef | None = None
    source_url: str | None = None
    source_style: str | None = None

    @classmethod
    def parse(cls, value: str) -> "GitReference":
        locator = value.strip()
        if not locator or any(ord(char) < 32 for char in locator) or locator.startswith(("-", "\\\\", "//")):
            raise RepositoryError("Enter a Git clone URL or an absolute local repository path.", 422)
        if Path(locator).is_absolute():
            return cls._local(Path(locator))
        try:
            scp = SCP.fullmatch(locator)
            parsed = urlsplit(
                f"ssh://{scp['user']}@{scp['host']}/{scp['path']}" if scp else locator
            )
            host, port = parsed.hostname, parsed.port
        except ValueError as exc:
            raise RepositoryError("Enter a valid Git repository address.", 422) from exc
        if parsed.scheme == "file" and parsed.netloc in {"", "localhost"} and not parsed.query and not parsed.fragment:
            return cls._local(Path(url2pathname(parsed.path)))
        scheme = parsed.scheme.removeprefix("git+")
        if scheme not in {"http", "https", "ssh", "git"} or not host or not parsed.path.strip("/"):
            raise RepositoryError("Use an HTTP(S), SSH or Git clone URL, or an absolute local Git repository path.", 422)
        if host.startswith("-") or (parsed.username and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", parsed.username)):
            raise RepositoryError("The Git address contains an invalid login or host.", 422)
        if parsed.password is not None or (scheme != "ssh" and parsed.username is not None):
            raise RepositoryError("Keep credentials out of the URL. Use your configured Git credentials or SSH key.", 422)
        path = unquote(parsed.path)
        if parsed.query or parsed.fragment or any(ord(char) < 32 for char in path) or "\\" in path:
            raise RepositoryError("Enter the repository clone URL without a query string or fragment.", 422)
        if any(part in {".", ".."} for part in path.split("/")):
            raise RepositoryError("The Git URL contains an invalid path.", 422)
        if scheme == "https" and host == "github.com" and port is None:
            github = RepositoryRef.parse(urlunsplit((scheme, parsed.netloc, parsed.path, "", "")))
            return cls(locator, github.slug, f"v3:{github.slug.lower()}", github=github,
                       source_url=f"https://github.com/{github.slug}", source_style="github")
        remote = locator if scp else urlunsplit((scheme, parsed.netloc, parsed.path, "", ""))
        public_path = parsed.path.rstrip("/").removesuffix(".git")
        styles = {"github.com": "github", "gitlab.com": "gitlab", "bitbucket.org": "bitbucket", "codeberg.org": "gitea"}
        style = styles.get(host) if port is None else None
        location = f"{host}{public_path}" if host else public_path
        return cls(
            remote, location, "git:v1:" + hashlib.sha256(remote.encode()).hexdigest(),
            source_url=f"https://{host}{public_path}" if style else None, source_style=style,
        )

    @classmethod
    def _local(cls, path: Path) -> "GitReference":
        if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
            raise RepositoryError("Enter an absolute local repository path on this machine.", 422)
        try:
            resolved = str(path.resolve())
        except (OSError, RuntimeError) as exc:
            raise RepositoryError("Could not resolve the local repository path.", 422) from exc
        return cls(resolved, path.name or "Local repository",
                   "git:v1:" + hashlib.sha256(resolved.encode()).hexdigest(), local=True)
