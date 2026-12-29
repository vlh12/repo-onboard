import base64
import io
import zipfile

import pytest

from repo_onboard.integrations.github import GitHubClient, RepositoryError, RepositoryRef


@pytest.mark.parametrize("url", [
    "https://github.com/owner/repo/issues",
    "https://github.com@localhost/owner/repo",
    "https://github.com:443/owner/repo",
    "https://github.com/owner/..",
    "http://github.com/owner/repo",
])
def test_only_public_repo_url_shape_is_accepted(url):
    with pytest.raises(RepositoryError) as error:
        RepositoryRef.parse(url)
    assert error.value.status == 422


def test_clone_suffix_is_normalized():
    assert RepositoryRef.parse("https://github.com/Org/Repo.git").slug == "Org/Repo"


def test_pinned_tree_selects_source_and_reports_read_failure(monkeypatch):
    client = GitHubClient(None)
    root = "/repos/owner/repo"
    commit, tree, good, bad = (letter * 40 for letter in "abcd")
    responses = {
        root: {"private": False, "default_branch": "feature/dev", "description": "Demo"},
        root + "/commits/feature%2Fdev": {"sha": commit, "commit": {"tree": {"sha": tree}}},
        root + f"/git/trees/{tree}?recursive=1": {
            "truncated": True,
            "tree": [
                {"type": "blob", "path": "main.py", "sha": good, "size": 5},
                {"type": "blob", "path": "service.py", "sha": bad, "size": 5},
                {"type": "blob", "path": "node_modules/test_main.py", "sha": bad, "size": 5},
            ],
        },
        root + f"/git/blobs/{good}": {"encoding": "base64", "content": base64.b64encode(b"x = 1").decode()},
    }
    calls = []

    def read(endpoint):
        calls.append(endpoint)
        if endpoint == root + f"/git/blobs/{bad}":
            raise RepositoryError("Unavailable", 502)
        return responses[endpoint]

    monkeypatch.setattr(client, "_read", read)
    snapshot = client.snapshot(RepositoryRef("owner", "repo"))
    assert snapshot.commit == commit
    assert [source.path for source in snapshot.files] == ["main.py"]
    assert calls.count(root + f"/git/blobs/{bad}") == 1
    assert len(snapshot.warnings) == 2


def test_private_repository_is_rejected_before_downloading(monkeypatch):
    client = GitHubClient("token")
    calls = []

    def read(endpoint):
        calls.append(endpoint)
        return {"private": True}

    monkeypatch.setattr(client, "_read", read)
    with pytest.raises(RepositoryError, match="Only public"):
        client.snapshot(RepositoryRef("owner", "repo"))
    assert calls == ["/repos/owner/repo"]


def test_api_rate_limit_falls_back_to_commit_pinned_public_archive(monkeypatch):
    client = GitHubClient(None)
    commit = "a" * 40
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("repo/main.py", "from fastapi import FastAPI\napp = FastAPI()")
        archive.writestr("repo/README.md", "# Public app")
        archive.writestr("repo/../outside.py", "ignored")
        archive.writestr("repo/.env", "ignored")
    monkeypatch.setattr(client, "_read", MockRateLimit())
    calls = []

    def public_read(url, size):
        calls.append(url)
        return b"003f" + commit.encode() + b" HEAD\x00caps" if len(calls) == 1 else buffer.getvalue()

    monkeypatch.setattr(client, "_public_read", public_read)
    snapshot = client.snapshot(RepositoryRef("owner", "repo"))
    assert snapshot.commit == commit
    assert [file.path for file in snapshot.files] == ["README.md", "main.py"]
    assert calls[-1] == f"https://codeload.github.com/owner/repo/zip/{commit}"


class MockRateLimit:
    def __call__(self, endpoint):
        raise RepositoryError("Rate limited", 503)
