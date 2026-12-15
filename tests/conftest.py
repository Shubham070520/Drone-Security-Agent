from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.models import FrameEvent, TelemetryEvent
from app.perception.parser_rules import DetectionParser, Lexicon
from app.property import PropertyConfig, load_property_config
from app.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "scenarios"
BUNDLED_SCENARIOS = sorted(p.stem for p in SCENARIOS.glob("*.yaml"))


@pytest.fixture
def make_settings(tmp_path: Path):
    """Build Settings without reading the developer's .env file."""

    def _make(**overrides: object) -> Settings:
        values: dict[str, object] = {"database_path": tmp_path / "agent.db"}
        values.update(overrides)
        return Settings(_env_file=None, **values)  # type: ignore[call-arg]

    return _make


@pytest.fixture(scope="session")
def prop() -> PropertyConfig:
    return load_property_config(ROOT / "config" / "property.yaml")


@pytest.fixture(scope="session")
def lexicon() -> Lexicon:
    return Lexicon.load()


@pytest.fixture(scope="session")
def parser(lexicon: Lexicon, prop: PropertyConfig) -> DetectionParser:
    return DetectionParser(lexicon, zone_aliases=prop.zone_aliases())


@pytest.fixture
def t0(prop: PropertyConfig) -> datetime:
    return datetime(2026, 12, 15, 23, 0, tzinfo=prop.tz)


def frame_at(t0: datetime, seconds: float, frame_id: int = 1, text: str = "person") -> FrameEvent:
    return FrameEvent(
        drone_id="dock-01", t=t0 + timedelta(seconds=seconds), frame_id=frame_id, description=text
    )


def tel_at(t0: datetime, seconds: float, **fields: object) -> TelemetryEvent:
    return TelemetryEvent(drone_id="dock-01", t=t0 + timedelta(seconds=seconds), **fields)
