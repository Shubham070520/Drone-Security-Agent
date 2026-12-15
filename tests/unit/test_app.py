from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.storage.db import check_fts5


def test_ec_db_03_sqlite_has_fts5() -> None:
    check_fts5()  # raises StorageError if FTS5 is missing


def test_healthz_reports_llm_disabled_without_key(make_settings) -> None:
    with TestClient(create_app(make_settings(), web_dist=None)) as client:
        resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "version": "0.1.0", "llm": "disabled"}


def test_i5_healthz_does_not_leak_key(make_settings) -> None:
    settings = make_settings(openrouter_api_key="sk-or-test-secret")
    with TestClient(create_app(settings, web_dist=None)) as client:
        resp = client.get("/healthz")
    assert resp.json()["llm"] == "enabled"
    assert "sk-or-test-secret" not in resp.text


def test_startup_creates_database_directory(make_settings, tmp_path: Path) -> None:
    db = tmp_path / "nested" / "agent.db"
    with TestClient(create_app(make_settings(database_path=db), web_dist=None)):
        pass
    assert db.parent.is_dir()


def test_api_routes_win_over_static_dashboard(make_settings, tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>dashboard</html>", encoding="utf-8")
    with TestClient(create_app(make_settings(), web_dist=dist)) as client:
        assert client.get("/api/version").json() == {"version": "0.1.0"}
        assert "dashboard" in client.get("/").text
