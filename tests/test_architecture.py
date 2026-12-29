import json
from unittest.mock import Mock

import pytest

from repo_onboard.domain.analyzer import analyze
from repo_onboard.domain.architecture import ArchitectureDraft, build_context, grounded_architecture
from repo_onboard.integrations.ollama import OllamaClient, OllamaError
from repo_onboard.web.app import demo_snapshot


def draft_for(context):
    ids = {file.path: file.id for file in context.files}
    return {
        "overview": "A complaint intake system.",
        "nodes": [
            {"id": "api", "title": "HTTP routes", "layer": "entry", "summary": "Handles requests.", "files": [ids["routes.py"]]},
            {"id": "service", "title": "Complaint service", "layer": "application", "summary": "Prepares records.", "files": [ids["service.py"]]},
            {"id": "invented", "title": "Redis", "layer": "data", "summary": "Caches records.", "files": ["F99"]},
        ],
        "edges": [
            {"source": "api", "target": "service", "label": "Records complaints"},
            {"source": "service", "target": "api", "label": "Returns a response"},
            {"source": "service", "target": "invented", "label": "Caches a record"},
        ],
    }


def test_architecture_checks_files_and_distinguishes_edge_evidence():
    snapshot = demo_snapshot()
    context = build_context(snapshot, analyze(snapshot))
    result = grounded_architecture(ArchitectureDraft.model_validate(draft_for(context)), context, "local")
    assert [node["files"] for node in result["nodes"]] == [["routes.py"], ["service.py"]]
    assert [edge["observed"] for edge in result["edges"]] == [True, False]
    assert result["warnings"]


def test_ollama_receives_source_and_strict_output_schema(monkeypatch):
    snapshot = demo_snapshot()
    context = build_context(snapshot, analyze(snapshot))
    connection = Mock()
    connection.getresponse.return_value.status = 200
    connection.getresponse.return_value.read.return_value = json.dumps({
        "message": {"content": json.dumps(draft_for(context))},
    }).encode()
    monkeypatch.setattr("repo_onboard.integrations.ollama.HTTPConnection", lambda *args, **kwargs: connection)
    result = OllamaClient("http://127.0.0.1:11434", "qwen3:4b", 30).generate(context)
    assert result["model"] == "qwen3:4b"
    assert connection.request.call_args.args == ("POST", "/api/chat")
    body = json.loads(connection.request.call_args.kwargs["body"])
    assert body["format"]["properties"]["nodes"]
    assert body["think"] is False
    source = json.loads(body["messages"][1]["content"])
    assert any("def create_complaint" in file["excerpt"] for file in source["files"])
    connection.close.assert_called_once()


def test_unavailable_ollama_returns_a_clear_error(monkeypatch):
    snapshot = demo_snapshot()
    context = build_context(snapshot, analyze(snapshot))
    connection = Mock()
    connection.request.side_effect = ConnectionRefusedError
    monkeypatch.setattr("repo_onboard.integrations.ollama.HTTPConnection", lambda *args, **kwargs: connection)
    with pytest.raises(OllamaError, match="Could not reach Ollama") as error:
        OllamaClient("http://127.0.0.1:11434", "local", 30).generate(context)
    assert error.value.status == 503
