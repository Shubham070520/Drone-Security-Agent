from pathlib import Path

import pytest

from app.settings import Settings


@pytest.fixture
def make_settings(tmp_path: Path):
    """Build Settings without reading the developer's .env file."""

    def _make(**overrides: object) -> Settings:
        values: dict[str, object] = {"database_path": tmp_path / "agent.db"}
        values.update(overrides)
        return Settings(_env_file=None, **values)  # type: ignore[call-arg]

    return _make
