import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from repo_onboard.domain.models import Snapshot, SourceFile
from repo_onboard.domain.repository_files import MAX_FILE_BYTES, MAX_SOURCE_FILES, decode_source, eligible_path, prioritized_paths

from .git_reference import HASH_PATTERN, GitReference
from .github import RepositoryError

MAX_CLONE_BYTES = 150_000_000
MAX_CLONE_SECONDS = 75
MAX_TREE_BYTES = 12_000_000


def _object_bytes(directory: Path) -> int:
    total = 0
    for parent, _, files in os.walk(directory / "objects"):
        for file in files:
            try:
                total += (Path(parent) / file).stat().st_size
            except FileNotFoundError:
                continue
            if total > MAX_CLONE_BYTES:
                return total
    return total


class NativeGit:
    def __init__(self, executable: str | None = None) -> None:
        self.executable = executable or shutil.which("git")

    def _environment(self) -> dict[str, str]:
        env = {
            key: value for key, value in os.environ.items()
            if not key.upper().startswith("GIT_")
        }
        env.update(
            GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never",
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
            GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes",
        )
        return env

    def _arguments(self, *args: str) -> list[str]:
        if self.executable is None:
            raise RepositoryError("Native Git is required for this URL. Install Git and add it to PATH.", 503)
        return [
            self.executable, "-c", "protocol.allow=never",
            "-c", "protocol.http.allow=always", "-c", "protocol.https.allow=always",
            "-c", "protocol.ssh.allow=always", "-c", "protocol.git.allow=always",
            *args,
        ]

    def _capture(self, directory: Path, *args: str, stdin: bytes | None = None) -> bytes:
        command = self._arguments("-C", str(directory), *args)
        try:
            result = subprocess.run(
                command, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=self._environment(), timeout=16, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RepositoryError("Git could not read the repository within the local limits.", 502) from exc
        if result.returncode:
            raise RepositoryError("The repository has no readable HEAD commit or tree.", 422)
        return result.stdout

    def _clone(self, ref: GitReference, staging: Path, *, shallow: bool) -> tuple[Path, bool]:
        directory = staging / ("shallow.git" if shallow else "full.git")
        command = self._arguments("clone", "--bare", "--template=", "--no-tags", "--single-branch",
                                  "--no-local", *(("--depth", "1") if shallow else ()),
                                  "--", ref.locator, str(directory))
        log = staging / "git.stderr"
        deadline = time.monotonic() + MAX_CLONE_SECONDS
        with log.open("wb") as errors:
            try:
                with subprocess.Popen(
                    command, cwd=staging, env=self._environment(), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=errors,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ) as process:
                    while process.poll() is None:
                        if _object_bytes(directory) > MAX_CLONE_BYTES or time.monotonic() > deadline:
                            process.kill()
                            raise RepositoryError("The Git download exceeded the local size or time limit.", 422)
                        time.sleep(.15)
                    status = process.returncode
            except OSError as exc:
                raise RepositoryError("Could not start native Git.", 502) from exc
        if status == 0:
            if _object_bytes(directory) > MAX_CLONE_BYTES:
                raise RepositoryError("The Git download exceeded the local size limit.", 422)
            return directory, False
        message = log.read_bytes()[-8192:].lower()
        if shallow and b"does not support shallow" in message:
            return directory, True
        if b"permission denied" in message or b"authentication" in message or b"terminal prompts disabled" in message:
            raise RepositoryError("Git access was denied. For private repositories use a configured SSH key or a local clone.", 401)
        if b"host key verification failed" in message:
            raise RepositoryError("SSH host verification failed. Verify the host key with Git outside the app before retrying.", 502)
        raise RepositoryError("Git could not open this repository. Check the clone URL, access, and connectivity.", 502)

    def snapshot(self, ref: GitReference) -> Snapshot:
        if ref.local:
            directory = Path(ref.locator)
            if not directory.is_dir():
                raise RepositoryError("The local repository directory could not be found.", 404)
            return self._read_tree(directory, ref)
        with tempfile.TemporaryDirectory(prefix="repo-onboard-git-") as area:
            staging = Path(area)
            directory, retry_full = self._clone(ref, staging, shallow=True)
            if retry_full:
                directory, _ = self._clone(ref, staging, shallow=False)
            return self._read_tree(directory, ref)

    def _read_tree(self, directory: Path, ref: GitReference) -> Snapshot:
        commit = self._capture(directory, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
        if re.fullmatch(HASH_PATTERN, commit) is None:
            raise RepositoryError("Git did not return a valid commit.", 502)
        tree = self._capture(directory, "ls-tree", "-r", "-l", "-z", "--full-tree", commit)
        if len(tree) > MAX_TREE_BYTES:
            raise RepositoryError("The repository tree exceeds the local analysis limit.", 422)
        blobs: dict[str, str] = {}
        oversized = False
        for entry in tree.split(b"\x00"):
            prefix, separator, raw_path = entry.partition(b"\t")
            fields = prefix.split()
            if not separator or len(fields) != 4 or fields[0] not in {b"100644", b"100755"} or fields[1] != b"blob":
                continue
            path = raw_path.decode("utf-8", errors="replace")
            if not eligible_path(path):
                continue
            if not fields[3].isdigit() or int(fields[3]) > MAX_FILE_BYTES:
                oversized = True
                continue
            oid = fields[2].decode("ascii")
            if re.fullmatch(HASH_PATTERN, oid):
                blobs[path] = oid
        paths = prioritized_paths(blobs)
        # A few extra candidates let text files survive early binary or unsupported encodings.
        selected = paths[:MAX_SOURCE_FILES + 12]
        if not selected:
            raise RepositoryError("No files within the source limits were found at HEAD.", 422)
        payload = self._capture(
            directory, "cat-file", "--batch", stdin="".join(blobs[path] + "\n" for path in selected).encode("ascii"),
        )
        files: list[SourceFile] = []
        offset = 0
        for path in selected:
            end = payload.find(b"\n", offset)
            header = payload[offset:end].split() if end >= 0 else []
            if len(header) != 3 or header[0].decode("ascii") != blobs[path] or header[1] != b"blob" or not header[2].isdigit():
                raise RepositoryError("Git returned an unreadable blob stream.", 502)
            length = int(header[2])
            offset = end + 1 + length
            if length > MAX_FILE_BYTES or payload[offset:offset + 1] != b"\n":
                raise RepositoryError("Git returned an invalid blob size.", 502)
            text = decode_source(payload[end + 1:offset])
            offset += 1
            if text is not None and text.strip():
                files.append(SourceFile(path, text))
                if len(files) >= MAX_SOURCE_FILES:
                    break
        if not files:
            raise RepositoryError("No readable text files were found within the source limits.", 422)
        warnings = ("Source limits applied. The report covers selected files only.",) if (
            oversized or len(paths) > MAX_SOURCE_FILES
        ) else ()
        return Snapshot(ref.display, commit, None, tuple(files), warnings)
