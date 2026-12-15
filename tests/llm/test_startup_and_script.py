"""Start-up capability check and scripts/check_models.py (EC-ROUTE-02)."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from tests.conftest import ROOT
from tests.llm import payloads

HAIKU, SONNET = "anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.5"


def _fetcher(catalogue=None, error: Exception | None = None):
    async def fetch():
        if error:
            raise error
        return catalogue

    return fetch


def test_startup_disables_a_workload_whose_model_fails(make_settings, caplog) -> None:
    caplog.set_level(logging.WARNING)
    settings = make_settings(
        openrouter_api_key="k", decision_model="vendor/text-only", qa_model=HAIKU
    )
    app = create_app(settings, web_dist=None, catalogue_fetcher=_fetcher(payloads.catalogue()))
    with TestClient(app):
        pass
    assert not app.state.models.enabled("decision") and app.state.models.enabled("qa")
    assert "vendor/text-only" in caplog.text


def test_startup_keeps_config_if_catalogue_unreachable(make_settings, caplog) -> None:
    caplog.set_level(logging.WARNING)
    settings = make_settings(openrouter_api_key="k", decision_model=SONNET)
    app = create_app(settings, web_dist=None, catalogue_fetcher=_fetcher(error=OSError("offline")))
    with TestClient(app):
        pass
    assert app.state.models.enabled("decision") and "model check skipped" in caplog.text


def test_startup_skips_check_without_key(make_settings) -> None:
    called = []

    async def fetch():
        called.append(True)
        return []

    app = create_app(make_settings(decision_model=SONNET), web_dist=None, catalogue_fetcher=fetch)
    with TestClient(app):
        pass
    assert called == [] and not app.state.models.enabled("decision")


@pytest.fixture
def check_models():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "check_models", ROOT / "scripts" / "check_models.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@pytest.fixture
def catalogue_file(tmp_path):
    path = tmp_path / "models.json"
    path.write_text(json.dumps({"data": payloads.catalogue()}), encoding="utf-8")
    return path


def _env(monkeypatch, **values) -> None:
    for name in (
        "EXTRACTION_MODEL",
        "DECISION_MODEL",
        "SUMMARY_MODEL",
        "QA_MODEL",
        "VISION_MODEL",
        "DECISION_ESCALATION_MODEL",
        "LLM_FALLBACK_MODEL",
    ):
        monkeypatch.setenv(name, "")
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(ROOT / "tests")  # no .env here


def test_check_models_ok(check_models, catalogue_file, monkeypatch, capsys) -> None:
    _env(monkeypatch, DECISION_MODEL=SONNET, QA_MODEL=HAIKU)
    assert check_models.main(["--catalogue", str(catalogue_file)]) == 0
    assert capsys.readouterr().out.strip().endswith("OK")


def test_check_models_reports_problems(check_models, catalogue_file, monkeypatch, capsys) -> None:
    _env(monkeypatch, DECISION_MODEL="vendor/text-only")
    assert check_models.main(["--catalogue", str(catalogue_file)]) == 1
    assert "missing structured_outputs, tools" in capsys.readouterr().out


def test_check_models_bad_catalogue(check_models, tmp_path, monkeypatch) -> None:
    _env(monkeypatch, DECISION_MODEL=SONNET)
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert check_models.main(["--catalogue", str(bad)]) == 2
