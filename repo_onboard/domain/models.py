from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class SourceFile:
    path: str
    text: str


@dataclass(frozen=True, slots=True)
class Snapshot:
    repository: str
    commit: str | None
    description: str | None
    files: tuple[SourceFile, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Location:
    path: str
    line: int


@dataclass(frozen=True, slots=True)
class Step:
    symbol: str
    summary: str
    location: Location
    relationship: Literal["handler", "dependency", "call"]
    parent_symbol: str | None = None


@dataclass(frozen=True, slots=True)
class Endpoint:
    id: str
    method: str
    path: str
    steps: tuple[Step, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Component:
    path: str
    role: Literal["application", "routes", "support"]


@dataclass(frozen=True, slots=True)
class Connection:
    source: str
    target: str
    relationship: Literal["router", "call", "dependency"]


@dataclass(frozen=True, slots=True)
class Report:
    repository: str
    commit: str | None
    description: str | None
    readme_excerpt: str | None
    applications: tuple[Location, ...]
    components: tuple[Component, ...]
    connections: tuple[Connection, ...]
    endpoints: tuple[Endpoint, ...]
    warnings: tuple[str, ...]
