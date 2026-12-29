import base64
import binascii
import io
import json
import re
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from repo_onboard.domain.models import Snapshot, SourceFile
from repo_onboard.domain.repository_files import MAX_FILE_BYTES, MAX_SOURCE_FILES, decode_source, eligible_path, prioritized_paths

REPOSITORY_URL = re.compile(r"/([A-Za-z0-9-]{1,39})/([A-Za-z0-9_.-]{1,100})/?")
SHA = re.compile(r"[a-f0-9]{40}")
MAX_RESPONSE_BYTES = 9_000_000
MAX_ARCHIVE_BYTES = 24_000_000


class RepositoryError(Exception):
    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class RepositoryRef:
    owner: str
    name: str

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    @classmethod
    def parse(cls, value: str) -> "RepositoryRef":
        try:
            url = urlsplit(value.strip())
        except ValueError as exc:
            raise RepositoryError("Enter a public GitHub repository URL.", 422) from exc
        match = REPOSITORY_URL.fullmatch(url.path)
        if url.scheme != "https" or url.netloc.lower() != "github.com" or (
            match is None or url.query or url.fragment
        ):
            raise RepositoryError("Enter a URL like https://github.com/owner/repository.", 422)
        owner, name = match.groups()
        name = name.removesuffix(".git")
        if name in {"", ".", ".."}:
            raise RepositoryError("Enter a valid GitHub repository name.", 422)
        return cls(owner, name)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubClient:
    def __init__(self, token: str | None) -> None:
        self.token = token

    def _read(self, endpoint: str) -> dict:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "RepoOnboard/0.1"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = Request(f"https://api.github.com{endpoint}", headers=headers)
        try:
            with build_opener(_NoRedirect()).open(request, timeout=8) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise RepositoryError("This repository exceeds the GitHub response limit.", 422)
            result = json.loads(payload)
        except HTTPError as exc:
            if exc.code == 429 or (exc.code == 403 and exc.headers.get("X-RateLimit-Remaining") == "0"):
                raise RepositoryError("GitHub rate limit reached. Try later or configure GITHUB_TOKEN.", 503) from exc
            if exc.code in {301, 302, 307, 308, 404, 410}:
                raise RepositoryError("Repository data is unavailable. Check the current public GitHub URL.", 404) from exc
            if exc.code == 409:
                raise RepositoryError("This repository has no analyzable commits.", 422) from exc
            if exc.code in {401, 403}:
                raise RepositoryError("GitHub denied access. Check GITHUB_TOKEN and the repository URL.", 502) from exc
            raise RepositoryError("GitHub returned an unexpected response. Try again shortly.", 502) from exc
        except (TimeoutError, URLError, OSError) as exc:
            raise RepositoryError("Could not reach GitHub. Check your connection and retry.", 502) from exc
        except (ValueError, UnicodeError) as exc:
            raise RepositoryError("GitHub returned an unreadable response.", 502) from exc
        if not isinstance(result, dict):
            raise RepositoryError("GitHub returned an unexpected response.", 502)
        return result

    def snapshot(self, ref: RepositoryRef) -> Snapshot:
        try:
            return self._snapshot_api(ref)
        except RepositoryError as exc:
            if exc.status != 503:
                raise
            try:
                return self._snapshot_public_archive(ref)
            except RepositoryError as fallback:
                raise RepositoryError(f"{exc} The public archive fallback could not complete: {fallback}", exc.status) from fallback

    def _snapshot_api(self, ref: RepositoryRef) -> Snapshot:
        base = f"/repos/{ref.slug}"
        metadata = self._read(base)
        if metadata.get("private") is not False:
            raise RepositoryError("Only public GitHub repositories are supported.", 422)
        branch = metadata.get("default_branch")
        if not isinstance(branch, str) or not branch:
            raise RepositoryError("This repository has no default branch.", 422)
        commit_data = self._read(f"{base}/commits/{quote(branch, safe='')}")
        commit = commit_data.get("sha")
        if not isinstance(commit, str) or SHA.fullmatch(commit) is None:
            raise RepositoryError("GitHub did not return a valid commit.", 502)
        commit_body = commit_data.get("commit")
        tree_ref = commit_body.get("tree") if isinstance(commit_body, dict) else None
        tree_sha = tree_ref.get("sha") if isinstance(tree_ref, dict) else None
        if not isinstance(tree_sha, str) or SHA.fullmatch(tree_sha) is None:
            raise RepositoryError("GitHub did not return a valid tree reference.", 502)
        tree = self._read(f"{base}/git/trees/{tree_sha}?recursive=1")
        entries = tree.get("tree")
        if not isinstance(entries, list):
            raise RepositoryError("GitHub did not return a valid file tree.", 502)

        warnings: list[str] = []
        if tree.get("truncated"):
            warnings.append("GitHub returned a partial file tree. Some endpoints may be missing.")
        eligible: dict[str, str] = {}
        oversized = 0
        source_count = 0
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("type") != "blob":
                continue
            path, sha, size = entry.get("path"), entry.get("sha"), entry.get("size")
            if not isinstance(path, str) or not eligible_path(path):
                continue
            source_count += 1
            if not isinstance(size, int) or size > MAX_FILE_BYTES:
                oversized += 1
                continue
            if isinstance(sha, str) and SHA.fullmatch(sha):
                eligible[path] = sha
        if len(eligible) > MAX_SOURCE_FILES or oversized:
            warnings.append("Source limits applied. The report covers selected files only.")
        if not source_count:
            raise RepositoryError("No supported source or documentation files were found.", 422)
        selected = [(path, eligible[path]) for path in prioritized_paths(eligible)[:MAX_SOURCE_FILES]]

        def read_file(item: tuple[str, str]) -> SourceFile | RepositoryError | None:
            path, sha = item
            try:
                blob = self._read(f"{base}/git/blobs/{sha}")
                content = blob.get("content")
                if blob.get("encoding") != "base64" or not isinstance(content, str):
                    raise ValueError("Unexpected blob encoding")
                raw = base64.b64decode("".join(content.split()), validate=True)
                if len(raw) > MAX_FILE_BYTES:
                    raise ValueError("Blob exceeds source limit")
                text = decode_source(raw)
                return SourceFile(path, text) if text is not None else None
            except RepositoryError as exc:
                return exc
            except (ValueError, UnicodeError, binascii.Error):
                return RepositoryError("A source file could not be decoded as UTF-8.", 502)

        with ThreadPoolExecutor(max_workers=6) as executor:
            results = list(executor.map(read_file, selected))
        files = tuple(result for result in results if isinstance(result, SourceFile))
        failures = [result for result in results if isinstance(result, RepositoryError)]
        if not files:
            if failures:
                raise next((failure for failure in failures if failure.status == 503), failures[0])
            raise RepositoryError("No readable repository text files were found within the analysis limits.", 422)
        if failures:
            warnings.append(f"{len(failures)} selected files could not be read. The report may be incomplete.")
        description = metadata.get("description")
        return Snapshot(
            ref.slug, commit, description[:400] if isinstance(description, str) else None,
            files, tuple(warnings),
        )

    def _public_read(self, url: str, size: int) -> bytes:
        # These two requests are deliberately credential-free, even with a configured API token.
        request = Request(url, headers={"User-Agent": "RepoOnboard/0.1"})
        try:
            with build_opener(_NoRedirect()).open(request, timeout=15) as response:
                return response.read(size)
        except (TimeoutError, URLError, OSError) as exc:
            raise RepositoryError("The GitHub public download was unavailable.", 502) from exc

    def _snapshot_public_archive(self, ref: RepositoryRef) -> Snapshot:
        advertised = self._public_read(
            f"https://github.com/{ref.slug}.git/info/refs?service=git-upload-pack", 8192,
        )
        head = re.search(rb"[a-f0-9]{4}([a-f0-9]{40}) HEAD(?:\x00|\n)", advertised)
        if head is None:
            raise RepositoryError("Could not resolve the public default-branch commit.", 502)
        commit = head.group(1).decode("ascii")
        content = self._public_read(f"https://codeload.github.com/{ref.slug}/zip/{commit}", MAX_ARCHIVE_BYTES + 1)
        if len(content) > MAX_ARCHIVE_BYTES:
            raise RepositoryError("The public archive exceeds 24 MB.", 422)
        warnings = ["GitHub API quota was exhausted. Source was read from the public archive."]
        files: list[SourceFile] = []
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                selected: dict[str, zipfile.ZipInfo] = {}
                oversized = False
                for entry in archive.infolist():
                    _, separator, path = entry.filename.partition("/")
                    if (not separator or entry.is_dir() or "\\" in path
                            or any(part in {"", ".", ".."} for part in path.split("/"))
                            or stat.S_ISLNK(entry.external_attr >> 16) or not eligible_path(path)):
                        continue
                    if entry.file_size > MAX_FILE_BYTES:
                        oversized = True
                        continue
                    selected[path] = entry
                if oversized or len(selected) > MAX_SOURCE_FILES:
                    warnings.append("Source limits applied. The report covers selected files only.")
                unreadable = 0
                for path in prioritized_paths(selected)[:MAX_SOURCE_FILES]:
                    try:
                        with archive.open(selected[path]) as source:
                            raw = source.read(MAX_FILE_BYTES + 1)
                        if len(raw) <= MAX_FILE_BYTES:
                            text = decode_source(raw)
                            if text is not None:
                                files.append(SourceFile(path, text))
                    except (ValueError, RuntimeError, OSError, zipfile.BadZipFile):
                        unreadable += 1
                if unreadable:
                    warnings.append(f"{unreadable} selected archive files could not be read.")
        except (zipfile.BadZipFile, OSError) as exc:
            raise RepositoryError("The public archive was unreadable.", 502) from exc
        if not files:
            raise RepositoryError("The public archive has no supported files within the source limits.", 422)
        return Snapshot(ref.slug, commit, None, tuple(files), tuple(warnings))
