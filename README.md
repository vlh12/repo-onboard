# Repo Onboard

Repo Onboard helps a new developer navigate a Git repository. Paste a clone URL or an absolute path to get a source-linked architecture from local Ollama. The architecture pass works from text in the repository, including code, documentation, manifests, scripts, schemas, and infrastructure configuration. FastAPI repositories also get deterministic endpoint walkthroughs. The bundled complaint intake example works offline.

## Quick start on Windows

Install Python 3.11 or newer. Install Git on PATH for native repository imports. Open PowerShell in this directory and run:

```powershell
python -m venv .venv
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m uvicorn repo_onboard.web.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000), then select **Explore the example**. Choose **POST /api/complaints** and open a source link to follow the handler, injected dependency, service, and storage function. To check the server from another PowerShell window, run `Invoke-RestMethod http://127.0.0.1:8000/api/health`.

For the AI diagram, start the local Ollama app and check the configured model with `ollama list`. The default chat model is `qwen3:4b`. If it is missing, run `ollama pull qwen3:4b` or set `OLLAMA_MODEL` in `.env` to an installed chat model, then restart Repo Onboard. Select **Generate with Ollama** in the example, or enter a repository address to generate automatically after the source loads.

## Repository addresses

- Use the repository's Clone address. HTTP(S), SSH, SCP-style SSH, and the native Git protocol are accepted. This covers public GitHub URLs and standard Git endpoints on GitLab, Bitbucket, Codeberg, and self-hosted servers.
- For an SSH repository, configure an SSH key or agent and verify the host key using your normal Git client before opening it in Repo Onboard. For private HTTPS repositories, use your normal Git client to clone it locally, then enter the local path. Credentials should stay out of the address.
- For a local repository, enter its absolute directory path, such as `C:\Projects\my-repository`, or a local `file:///` URL. The reader uses the committed HEAD; commit changes first if you want them in the report.
- GitHub, GitLab.com, Bitbucket.org, and Codeberg source links open the pinned commit in the host. Other remotes and local paths use a local source preview, limited to the first 24,000 characters of a selected file.

Select a component to inspect its purpose, source files, and connections. Drag the background to pan, use the zoom buttons, Ctrl + scroll (⌘ + scroll on macOS), or pinch to zoom, and select **Fit to view** to recenter the diagram. With the canvas focused, use the arrow keys, +, −, and Home.

Use `Copy-Item` on initial setup. Preserve an existing `.env` when upgrading.

## Quick start on macOS or Linux

```sh
python3 -m venv .venv
cp -n .env.example .env
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pytest
.venv/bin/python -m uvicorn repo_onboard.web.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

## Configuration

The app loads `.env` from the directory where it starts. Process environment values take precedence.

| Setting | Default | Purpose |
| --- | --- | --- |
| `GITHUB_TOKEN` | Empty | Optional GitHub API token for higher rate limits. Public analysis works without a token while quota is available. |
| `REPO_ONBOARD_DATA_DIR` | `.data` | Directory for the local SQLite report cache. |
| `REPO_ONBOARD_CACHE_TTL_SECONDS` | `600` | Seconds a saved report can be reused. Use `0` to disable caching. |
| `REPO_ONBOARD_LOG_LEVEL` | `INFO` | Minimum level for structured application logs. |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Local Ollama server. Loopback addresses are required. |
| `OLLAMA_MODEL` | `qwen3:4b` | Name of the locally installed chat model. |
| `OLLAMA_TIMEOUT_SECONDS` | `180` | Time allowed for an Ollama request. |

**Refresh report** bypasses the cache and analyzes the current default-branch commit. Logs include the request ID, route, status, and elapsed time. Requests to GitHub use bounded file counts, response sizes, concurrency, and network timeouts.

## How a report is produced

1. The API validates the URL and checks the local cache.
2. The public GitHub adapter pins the default branch to a commit. If the API quota is exhausted, it can read a commit-pinned public archive of up to 24 MB. Other remote imports use native Git to read a bare, shallow snapshot. Servers without shallow HTTP support may use a bounded full import. The remote import is limited to about 150 MB of Git objects and 75 seconds per attempt. Local imports read objects directly from the existing repository.
3. The analyzer parses source text with Python's AST. It indexes imports, module-level FastAPI and APIRouter objects, explicit router registration, and decorated HTTP handlers. It follows resolvable calls to module-level functions and explicit route dependencies.
4. The browser draws the validated source relationships and highlights the selected endpoint's files. GitHub links include the analyzed commit and, where available, the line number. The bundled example opens source in a local viewer.

5. The local architecture pass sends Ollama up to 14 excerpts totaling 10,000 source characters, plus repository metadata and detected relationships. The app checks component citations against that input. Solid arrows have a corresponding static source link. Dashed arrows are model interpretations. Generated diagrams are cached locally by model and commit, and **Regenerate** requests a new result.

The source stage reads up to 36 selected files of up to 120 KB each. The sampler balances entry points, manifests, interfaces, business logic, data, deployment configuration, and documentation where available. The architecture view supports text-based projects across languages. Empty repositories, binary-only projects, unsupported text encodings, inaccessible hosts, and over-limit downloads can produce a clear error or a partial report. Endpoint tracing is specific to statically registered FastAPI routes and may omit dynamic imports or runtime wiring. Source context and bounded local previews are cached on this host. Ollama receives excerpts over loopback.

## Project layout

```text
repo-onboard/
  .env.example
  pyproject.toml
  repo_onboard/
    config.py
    service.py            Analysis orchestration and admission
    domain/               Typed report model and Python AST analyzer
    integrations/         Public GitHub snapshot adapter
    storage/              SQLite report cache
    web/                  FastAPI app and dependency-free browser UI
    examples/complaints/  Offline demonstration source
  tests/                  Analyzer, GitHub adapter, cache, and API tests
```

The server binds to loopback in the documented commands. Keep it local unless you add authentication and deployment protections appropriate for shared access. No repository code is imported or executed during analysis.
