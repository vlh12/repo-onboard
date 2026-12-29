import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .models import Report, Snapshot
from .repository_files import prioritized_paths

MAX_FILES = 14
MAX_EXCERPT = 1100
MAX_SOURCE_TEXT = 10_000
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class Evidence(BaseModel):
    id: str
    path: str
    excerpt: str


class ArchitectureContext(BaseModel):
    repository: str
    commit: str | None
    description: str | None
    files: list[Evidence]
    observed_relationships: list[tuple[str, str, str]]
    observed_endpoints: list[str]
    file_inventory: list[str] = Field(default_factory=list)


class ArchitectureNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: ShortText
    title: ShortText
    layer: Literal["entry", "application", "data", "platform"]
    summary: Description
    files: Annotated[list[ShortText], Field(min_length=1, max_length=5)]


class ArchitectureEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: ShortText
    target: ShortText
    label: ShortText


class ArchitectureDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overview: Description
    nodes: Annotated[list[ArchitectureNode], Field(min_length=1, max_length=9)]
    edges: Annotated[list[ArchitectureEdge], Field(max_length=14)]


def build_context(snapshot: Snapshot, report: Report) -> ArchitectureContext:
    component_roles = {component.path: component.role for component in report.components}
    files: list[Evidence] = []
    remaining = MAX_SOURCE_TEXT
    sources = {source.path: source for source in snapshot.files}
    order = prioritized_paths(sources)
    important = [path for path in order if component_roles.get(path) in {"application", "routes"}]
    order = list(dict.fromkeys([*order[:2], *important[:4], *order]))
    for path in order:
        source = sources[path]
        if not remaining or len(files) >= MAX_FILES:
            break
        excerpt = source.text.strip()[:min(remaining, MAX_EXCERPT)]
        if excerpt:
            files.append(Evidence(id=f"F{len(files) + 1}", path=source.path, excerpt=excerpt))
            remaining -= len(excerpt)
    paths = {file.path: file.id for file in files}
    return ArchitectureContext(
        repository=snapshot.repository, commit=snapshot.commit, description=snapshot.description,
        files=files,
        observed_relationships=[
            (paths[edge.source], paths[edge.target], edge.relationship)
            for edge in report.connections if edge.source in paths and edge.target in paths
        ][:24],
        observed_endpoints=[f"{endpoint.method} {endpoint.path}" for endpoint in report.endpoints[:16]],
        file_inventory=order[:36],
    )


def grounded_architecture(draft: ArchitectureDraft, context: ArchitectureContext, model: str) -> dict:
    evidence = {file.id: file.path for file in context.files}
    nodes: dict[str, dict] = {}
    dropped = False
    for node in draft.nodes:
        cited_ids = list(dict.fromkeys(node.files))
        valid_ids = [file_id for file_id in cited_ids if file_id in evidence]
        if node.id in nodes or not valid_ids:
            dropped = True
            continue
        if len(valid_ids) != len(cited_ids):
            dropped = True
        nodes[node.id] = node.model_dump(exclude={"files"}) | {
            "files": [evidence[file_id] for file_id in valid_ids],
            "evidence_ids": valid_ids,
        }
    if not nodes:
        raise ValueError("The model did not cite any supplied files.")
    observed = {(source, target) for source, target, _ in context.observed_relationships}
    edges = []
    seen = set()
    for edge in draft.edges:
        pair = (edge.source, edge.target)
        if edge.source == edge.target or pair in seen or any(node_id not in nodes for node_id in pair):
            dropped = True
            continue
        seen.add(pair)
        supported = any((source, target) in observed for source in nodes[edge.source]["evidence_ids"]
                        for target in nodes[edge.target]["evidence_ids"])
        edges.append(edge.model_dump() | {"observed": supported})
    return {
        "overview": draft.overview, "nodes": list(nodes.values()), "edges": edges,
        "model": model, "files_reviewed": len(context.files),
        "warnings": ["Some model suggestions could not be linked to the supplied files."] if dropped else [],
    }


def context_message(context: ArchitectureContext) -> str:
    return json.dumps(context.model_dump(), ensure_ascii=False)
