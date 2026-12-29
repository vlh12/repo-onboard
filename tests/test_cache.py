from repo_onboard.storage.cache import ReportCache


def test_cache_updates_and_expires(tmp_path, monkeypatch):
    cache = ReportCache(tmp_path / "reports.sqlite3", 10)
    cache.initialize()
    monkeypatch.setattr("repo_onboard.storage.cache.time.time", lambda: 100)
    cache.put("key", {"value": 1})
    cache.put("key", {"value": 2})
    assert cache.get("key") == {"value": 2}
    monkeypatch.setattr("repo_onboard.storage.cache.time.time", lambda: 111)
    assert cache.get("key") is None


def test_zero_ttl_disables_cache(tmp_path):
    cache = ReportCache(tmp_path / "reports.sqlite3", 0)
    cache.initialize()
    cache.put("key", {"value": 1})
    assert cache.get("key") is None
