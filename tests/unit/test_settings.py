import pytest
from pydantic import ValidationError

from app.settings import Settings


def test_ec_dep_05_database_path_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)  # type: ignore[call-arg]
    assert "database_path" in str(exc.value)


def test_ec_dep_06_missing_key_disables_llm(make_settings) -> None:
    assert make_settings().llm_enabled is False


def test_blank_key_and_models_are_treated_as_unset(make_settings) -> None:
    settings = make_settings(openrouter_api_key="  ", decision_model="")
    assert settings.llm_enabled is False
    assert settings.workload_model("decision") is None


def test_i5_key_is_not_in_repr(make_settings) -> None:
    settings = make_settings(openrouter_api_key="sk-or-test-secret")
    assert settings.llm_enabled is True
    assert "sk-or-test-secret" not in repr(settings)
    assert "sk-or-test-secret" not in str(settings.model_dump())


def test_unknown_workload_is_rejected(make_settings) -> None:
    with pytest.raises(ValueError):
        make_settings().workload_model("poetry")
