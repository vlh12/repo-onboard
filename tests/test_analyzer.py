from textwrap import dedent

from repo_onboard.domain.analyzer import analyze
from repo_onboard.domain.models import Snapshot, SourceFile


def report_from(**sources):
    paths = {"api_package": "api/__init__.py"}
    return analyze(Snapshot(
        "owner/repo", "a" * 40, None,
        tuple(SourceFile(paths.get(path, path.replace("__", "/") + ".py"), dedent(text)) for path, text in sources.items()),
    ))


def test_nested_router_prefixes_relative_imports_and_dependencies():
    report = report_from(
        main="""
            from fastapi import FastAPI as Application
            from api import router as root
            app = Application()
            app.include_router(root, prefix="/v1")
        """,
        api_package="""
            from fastapi import APIRouter
            from .items import router as items
            router = APIRouter(prefix="/api")
            router.include_router(items, prefix="/inventory")
        """,
        api__items="""
            from fastapi import APIRouter, Depends
            from .service import save, actor
            router = APIRouter(prefix="/items")
            @router.post(path="/")
            async def create(user=Depends(actor)):
                return save(user)
        """,
        api__service="""
            def actor():
                return "operator"
            def save(user):
                return user
        """,
    )
    endpoint, = report.endpoints
    assert endpoint.path == "/v1/api/inventory/items/"
    assert [step.relationship for step in endpoint.steps] == ["handler", "dependency", "call"]
    assert [step.symbol for step in endpoint.steps] == ["api.items.create", "api.service.actor", "api.service.save"]
    assert {edge.relationship for edge in report.connections} == {"router", "call", "dependency"}
    assert report.applications[0].path == "main.py"


def test_reports_dynamic_and_unmounted_routes_conservatively():
    report = report_from(main="""
        from fastapi import FastAPI, APIRouter
        app = FastAPI()
        hidden = APIRouter()
        @hidden.get("/hidden")
        def hidden_route(): pass
        @app.get(PATH)
        def dynamic(): pass
        @app.api_route("/ping", methods=["GET", "POST"])
        def ping(): pass
    """)
    assert [(endpoint.method, endpoint.path) for endpoint in report.endpoints] == [
        ("GET", "/ping"), ("POST", "/ping")
    ]
    assert any("Dynamic route declaration" in warning for warning in report.warnings)


def test_shadowed_import_is_not_reported_as_a_call():
    report = report_from(
        main="""
            from fastapi import FastAPI
            from service import save
            app = FastAPI()
            @app.post("/")
            def route(save):
                return save()
        """,
        service="def save(): pass",
    )
    assert len(report.endpoints[0].steps) == 1


def test_syntax_failure_does_not_discard_other_files():
    report = report_from(bad="def broken(", main="from fastapi import FastAPI\napp = FastAPI()")
    assert report.applications[0].path == "main.py"
    assert not report.endpoints
    assert any("bad.py" in warning for warning in report.warnings)
