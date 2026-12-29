import shutil
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from repo_onboard.domain.analyzer import analyze
from repo_onboard.domain.architecture import build_context
from repo_onboard.integrations.git_reference import GitReference
from repo_onboard.integrations.github import RepositoryError
from repo_onboard.integrations.native_git import NativeGit
from repo_onboard.service import AnalysisService
from repo_onboard.storage.cache import ReportCache


@pytest.fixture
def git_available():
    if not shutil.which("git"):
        pytest.skip("native Git is not installed")


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], stderr=subprocess.STDOUT)


def repository(path, sources):
    path.mkdir()
    git(path, "init", "--initial-branch=main")
    for name, content in sources.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git(path, "add", ".")
    git(path, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-m", "Fixture")
    return path


@pytest.mark.parametrize("files", [
    {"main.rs": "fn main() {}", "Cargo.toml": "[package]\nname = 'fixture'"},
    {"main.tf": 'resource "example" "demo" {}', ".github/workflows/plan.yml": "name: plan"},
    {"README.md": "# Operations guide", "docs/chapter.rst": "Operational procedures"},
    {"recipes/example.custom": "(entrypoint (process-input))", "Makefile": "check:\n\ttrue"},
])
def test_committed_text_is_supported_without_a_language_allowlist(tmp_path, git_available, files):
    repo = repository(tmp_path / "fixture with spaces", files | {".env": "TOKEN=dummy"})
    for name in files:
        (repo / name).write_text("Uncommitted change", encoding="utf-8")
    snapshot = NativeGit().snapshot(GitReference.parse(repo.as_uri()))
    assert {file.path: file.text.strip() for file in snapshot.files} == files
    assert snapshot.commit == git(repo, "rev-parse", "HEAD").decode().strip()
    context = build_context(snapshot, analyze(snapshot))
    assert set(context.file_inventory) == set(files)
    assert context.files and not context.observed_endpoints


def test_generic_http_git_repository_and_commit_pinned_preview(tmp_path, git_available):
    repo = repository(tmp_path / "served-repository", {"build.zig": "pub fn build() void {}"})
    git(repo, "update-server-info")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as http:
        worker = Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{http.server_port}/served-repository/.git"
            cache = ReportCache(tmp_path / "reports.sqlite3", 600)
            cache.initialize()
            service = AnalysisService(None, cache)
            report = service.analyze_repository(url, refresh=False)["report"]
            assert report["source_url"] is None
            result = service.preview(url, report["commit"], "build.zig")
            assert result == {"path": "build.zig", "text": "pub fn build() void {}", "truncated": False}
            with pytest.raises(RepositoryError) as error:
                service.preview(url, report["commit"], ".git/config")
            assert error.value.status == 404
        finally:
            http.shutdown()
            worker.join(timeout=3)


@pytest.mark.parametrize(("address", "style"), [
    ("https://github.com/owner/project.git", "github"),
    ("git@gitlab.com:group/subgroup/project.git", "gitlab"),
    ("https://bitbucket.org/workspace/project.git", "bitbucket"),
    ("ssh://git@codeberg.org/owner/project.git", "gitea"),
    ("ssh://git@git.internal:2222/owner/project", None),
    ("git://git.internal/project.git", None),
])
def test_clone_address_and_source_link_style(address, style):
    assert GitReference.parse(address).source_style == style


@pytest.mark.parametrize("address", [
    "ext::command", "https://secret@git.example.org/team/project",
    "ssh://user:secret@host/team/repo", "file://untrusted-host/share/repo",
    "https://git.example.org/team/../project.git", "-option",
])
def test_invalid_or_credential_bearing_addresses(address):
    with pytest.raises(RepositoryError):
        GitReference.parse(address)
