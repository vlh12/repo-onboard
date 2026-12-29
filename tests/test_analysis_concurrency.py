from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event

from repo_onboard.service import AnalysisService
from repo_onboard.storage.cache import ReportCache
from repo_onboard.web.app import demo_snapshot


def test_repeat_architecture_requests_share_one_generation(tmp_path, monkeypatch):
    generating = Event()
    joined = Event()
    release = Event()

    class ObservableFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    class LocalModel:
        model = "test"
        calls = 0

        def generate(self, context):
            self.calls += 1
            generating.set()
            assert release.wait(5)
            return {"overview": "One shared result"}

    monkeypatch.setattr("repo_onboard.service.Future", ObservableFuture)
    cache = ReportCache(tmp_path / "reports.sqlite3", 600)
    cache.initialize()
    model = LocalModel()
    service = AnalysisService(None, cache)
    demo = demo_snapshot()

    def generate():
        return service.architecture(model, None, None, demo, refresh=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            first = pool.submit(generate)
            assert generating.wait(5)
            second = pool.submit(generate)
            assert joined.wait(5)
        finally:
            release.set()
        assert first.result(timeout=5) == second.result(timeout=5)
        assert model.calls == 1
