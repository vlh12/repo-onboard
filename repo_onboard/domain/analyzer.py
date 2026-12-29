import ast
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Iterable, Iterator, Literal

from .models import Component, Connection, Endpoint, Location, Report, Snapshot, Step

Function = ast.FunctionDef | ast.AsyncFunctionDef
FUNCTION_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "trace"}
MAX_ROUTES = 100
MAX_TRACE_STEPS = 24
MAX_TRACE_DEPTH = 5
MAX_ROUTER_VISITS = 250


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        root = _name(node.value)
        return f"{root}.{node.attr}" if root else None
    return None


def _keyword(call: ast.Call, name: str) -> ast.AST | None:
    return next((item.value for item in call.keywords if item.arg == name), None)


def _string(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _prefix(call: ast.Call) -> str | None:
    node = _keyword(call, "prefix")
    return "" if node is None else _string(node)


def _body_nodes(statements: Iterable[ast.AST]) -> Iterator[ast.AST]:
    iterators = [iter(statements)]
    while iterators:
        node = next(iterators[-1], None)
        if node is None:
            iterators.pop()
            continue
        if isinstance(node, (*FUNCTION_TYPES, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        iterators.append(ast.iter_child_nodes(node))


@dataclass(slots=True)
class Module:
    name: str
    path: str
    tree: ast.Module
    package: str
    imports: dict[str, str] = field(default_factory=dict)
    functions: dict[str, Function] = field(default_factory=dict)

    def qualify(self, node: ast.AST) -> str | None:
        dotted = _name(node)
        if not dotted:
            return None
        root, _, suffix = dotted.partition(".")
        resolved = self.imports.get(root, f"{self.name}.{root}")
        return f"{resolved}.{suffix}" if suffix else resolved


@dataclass(frozen=True, slots=True)
class Router:
    location: Location
    is_application: bool
    prefix: str | None


@dataclass(frozen=True, slots=True)
class Route:
    symbol: str
    method: str
    path: str
    decorator: ast.Call


def _load_modules(snapshot: Snapshot, warnings: list[str]) -> dict[str, Module]:
    modules: dict[str, Module] = {}
    for source in snapshot.files:
        if not source.path.endswith(".py"):
            continue
        parts = list(PurePosixPath(source.path).with_suffix("").parts)
        if len(parts) > 1 and parts[0] == "src":
            parts.pop(0)
        is_package = parts[-1] == "__init__" and len(parts) > 1
        if is_package:
            parts.pop()
        name = ".".join(parts)
        if name in modules:
            warnings.append(f"Ambiguous Python module {name}; skipped {source.path}.")
            continue
        try:
            tree = ast.parse(source.text, filename=source.path)
        except (SyntaxError, ValueError, RecursionError):
            warnings.append(f"Could not parse {source.path} with the local Python runtime.")
            continue
        module = Module(name, source.path, tree, name if is_package else name.rpartition(".")[0])
        for statement in tree.body:
            if isinstance(statement, ast.Import):
                for alias in statement.names:
                    root = alias.name.split(".")[0]
                    if alias.asname:
                        module.imports[alias.asname] = alias.name
                    else:
                        module.imports[root] = root
            elif isinstance(statement, ast.ImportFrom):
                package = module.package.split(".") if module.package else []
                if statement.level > len(package):
                    continue
                ancestors = package[: len(package) - statement.level + 1] if statement.level else []
                prefix = ".".join(part for part in [*ancestors, statement.module] if part)
                for alias in statement.names:
                    if alias.name != "*" and prefix:
                        module.imports[alias.asname or alias.name] = f"{prefix}.{alias.name}"
            elif isinstance(statement, FUNCTION_TYPES):
                module.functions[statement.name] = statement
        modules[name] = module
    return modules


def _resolve(symbol: str | None, modules: dict[str, Module]) -> str | None:
    visited: set[str] = set()
    while symbol and symbol not in visited:
        visited.add(symbol)
        module_name, _, member = symbol.rpartition(".")
        module = modules.get(module_name)
        if module is None or member not in module.imports or member in module.functions:
            return symbol
        symbol = module.imports[member]
    return None


def _find_routers(modules: dict[str, Module]) -> dict[str, Router]:
    routers: dict[str, Router] = {}
    for module in modules.values():
        for statement in module.tree.body:
            if isinstance(statement, ast.Assign):
                targets, value = statement.targets, statement.value
            elif isinstance(statement, ast.AnnAssign):
                targets, value = [statement.target], statement.value
            else:
                continue
            if not isinstance(value, ast.Call):
                continue
            constructor = module.qualify(value.func)
            if constructor not in {"fastapi.FastAPI", "fastapi.applications.FastAPI", "fastapi.APIRouter", "fastapi.routing.APIRouter"}:
                continue
            for target in targets:
                if isinstance(target, ast.Name):
                    routers[f"{module.name}.{target.id}"] = Router(
                        Location(module.path, statement.lineno),
                        constructor.endswith(".FastAPI"),
                        _prefix(value),
                    )
    return routers


def _find_mounts(
    modules: dict[str, Module], routers: dict[str, Router], warnings: list[str]
) -> dict[str, list[tuple[str, str]]]:
    mounts: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for module in modules.values():
        for statement in module.tree.body:
            if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
                continue
            call = statement.value
            if not isinstance(call.func, ast.Attribute) or call.func.attr != "include_router":
                continue
            parent = _resolve(module.qualify(call.func.value), modules)
            target = call.args[0] if call.args else _keyword(call, "router")
            child = _resolve(module.qualify(target), modules) if target is not None else None
            prefix = _prefix(call)
            if parent in routers and child in routers and child is not None and parent is not None and prefix is not None:
                mounts[parent].append((child, prefix))
            else:
                warnings.append(f"Could not resolve router registration in {module.path}:{call.lineno}.")
    return mounts


def _find_routes(
    modules: dict[str, Module], routers: dict[str, Router], warnings: list[str]
) -> dict[str, list[Route]]:
    routes: dict[str, list[Route]] = defaultdict(list)
    for module in modules.values():
        for function in module.functions.values():
            for decorator in function.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                method = decorator.func.attr
                router = _resolve(module.qualify(decorator.func.value), modules)
                if router is None or router not in routers or (method not in HTTP_METHODS and method != "api_route"):
                    continue
                path = _string(decorator.args[0] if decorator.args else _keyword(decorator, "path"))
                methods = [method.upper()]
                if method == "api_route":
                    values = _keyword(decorator, "methods")
                    methods = ["GET"] if values is None else []
                    if isinstance(values, (ast.List, ast.Tuple, ast.Set)):
                        candidates = [_string(value) for value in values.elts]
                        if all(candidate is not None for candidate in candidates):
                            methods = [candidate.upper() for candidate in candidates if candidate]
                if path is None or not methods:
                    warnings.append(f"Dynamic route declaration in {module.path}:{decorator.lineno}.")
                    continue
                routes[router].extend(
                    Route(f"{module.name}.{function.name}", verb, path, decorator)
                    for verb in dict.fromkeys(methods)
                )
    return routes


def _dependency_calls(function: Function, decorator: ast.Call | None) -> Iterator[ast.Call]:
    arguments = function.args
    roots: list[ast.AST] = [*arguments.defaults]
    roots.extend(default for default in arguments.kw_defaults if default is not None)
    parameters = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
    roots.extend(parameter.annotation for parameter in parameters if parameter.annotation is not None)
    if decorator is not None and (dependencies := _keyword(decorator, "dependencies")) is not None:
        roots.append(dependencies)
    yield from (node for node in _body_nodes(roots) if isinstance(node, ast.Call))


def _walk_route(route: Route, path: str, modules: dict[str, Module]) -> Endpoint:
    steps: list[Step] = []
    warnings: set[str] = set()
    seen: set[str] = set()

    def visit(
        symbol: str, relationship: Literal["handler", "dependency", "call"],
        parent: str | None, depth: int,
    ) -> None:
        if symbol in seen:
            return
        module_name, _, function_name = symbol.rpartition(".")
        module = modules.get(module_name)
        if module is None or function_name not in module.functions:
            return
        if depth > MAX_TRACE_DEPTH or len(steps) >= MAX_TRACE_STEPS:
            warnings.add("The walkthrough reached its analysis limit.")
            return
        seen.add(symbol)
        function = module.functions[function_name]
        docstring = ast.get_docstring(function)
        summary = docstring.split("\n", 1)[0][:240] if docstring else function_name.replace("_", " ").capitalize()
        steps.append(Step(symbol, summary, Location(module.path, function.lineno), relationship, parent))
        decorator = route.decorator if relationship == "handler" else None
        dependencies = _dependency_calls(function, decorator)
        for call in dependencies:
            if module.qualify(call.func) not in {"fastapi.Depends", "fastapi.Security", "fastapi.params.Depends", "fastapi.param_functions.Depends", "fastapi.param_functions.Security"}:
                continue
            target = call.args[0] if call.args else _keyword(call, "dependency")
            resolved = _resolve(module.qualify(target), modules) if target is not None else None
            target_module, _, target_name = (resolved or "").rpartition(".")
            dependency_module = modules.get(target_module)
            if resolved and dependency_module and target_name in dependency_module.functions:
                visit(resolved, "dependency", symbol, depth + 1)
            else:
                warnings.add(f"An injected dependency could not be resolved in {module.path}:{call.lineno}.")
        body = list(_body_nodes(function.body))
        parameters = [*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs]
        parameters.extend(param for param in (function.args.vararg, function.args.kwarg) if param)
        shadowed = {parameter.arg for parameter in parameters}
        shadowed.update(node.id for node in body if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store))
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                shadowed.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        for node in body:
            if isinstance(node, ast.Call):
                dotted = _name(node.func)
                if dotted is None or dotted.split(".")[0] in shadowed:
                    continue
                target = _resolve(module.qualify(node.func), modules)
                if target:
                    visit(target, "call", symbol, depth + 1)

    visit(route.symbol, "handler", None, 0)
    return Endpoint(f"{route.method} {path} {route.symbol}", route.method, path, tuple(steps), tuple(sorted(warnings)))


def analyze(snapshot: Snapshot) -> Report:
    warnings = list(snapshot.warnings)
    modules = _load_modules(snapshot, warnings)
    routers = _find_routers(modules)
    mounts = _find_mounts(modules, routers, warnings)
    routes = _find_routes(modules, routers, warnings)
    applications = tuple(router.location for router in routers.values() if router.is_application)
    endpoints: dict[str, Endpoint] = {}
    route_paths: set[str] = set()
    connections: set[Connection] = set()
    router_visits = 0

    def collect(symbol: str, prefix: str, chain: frozenset[str]) -> None:
        nonlocal router_visits
        if symbol in chain:
            warnings.append("A cyclic router registration was skipped.")
            return
        if router_visits >= MAX_ROUTER_VISITS or len(chain) >= 20:
            warnings.append("Some registrations exceeded the router traversal limits.")
            return
        router_visits += 1
        router = routers[symbol]
        if router.prefix is None:
            warnings.append(f"Dynamic router prefix in {router.location.path}:{router.location.line}.")
            return
        base = prefix + router.prefix
        if not router.is_application:
            route_paths.add(router.location.path)
        for route in routes.get(symbol, []):
            if len(endpoints) >= MAX_ROUTES:
                warnings.append(f"The report is limited to {MAX_ROUTES} endpoints.")
                break
            endpoint = _walk_route(route, base + route.path or "/", modules)
            endpoints.setdefault(endpoint.id, endpoint)
        for child, offset in mounts.get(symbol, []):
            target_path = routers[child].location.path
            if target_path != router.location.path:
                connections.add(Connection(router.location.path, target_path, "router"))
            collect(child, base + offset, chain | {symbol})

    for symbol, router in routers.items():
        if router.is_application:
            collect(symbol, "", frozenset())
    if not applications:
        warnings.append("No module-level FastAPI application was identified in the selected files.")
    elif not endpoints:
        warnings.append("No statically registered HTTP endpoints were identified.")
    application_paths = {location.path for location in applications}
    component_paths = application_paths | route_paths
    for endpoint in endpoints.values():
        locations = {step.symbol: step.location.path for step in endpoint.steps}
        component_paths.update(locations.values())
        for step in endpoint.steps:
            if step.parent_symbol and step.relationship != "handler":
                parent = locations[step.parent_symbol]
                if parent != step.location.path:
                    connections.add(Connection(parent, step.location.path, step.relationship))

    components = tuple(
        Component(path, "application" if path in application_paths else "routes" if path in route_paths else "support")
        for path in sorted(component_paths)
    )
    readme = next(
        (source.text.strip()[:900] for source in snapshot.files if "/" not in source.path and source.path.lower().startswith("readme")),
        None,
    )
    return Report(
        snapshot.repository, snapshot.commit, snapshot.description, readme, applications,
        components,
        tuple(sorted(
            (edge for edge in connections if edge.source in component_paths and edge.target in component_paths),
            key=lambda edge: (edge.source, edge.target, edge.relationship),
        )),
        tuple(sorted(endpoints.values(), key=lambda route: (route.path, route.method, route.id))),
        tuple(dict.fromkeys(warnings)),
    )
