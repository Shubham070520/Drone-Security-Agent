"""Runs started over HTTP (architecture §4.9, task 5.1).

Each run is a background task replaying one scenario through the same pipeline as the CLI, with:
- a `RecordingBus`: every published event is also stored in `run_events`, so SSE clients can
  catch up after a reconnect or when they fall behind (EC-API-04/06);
- a `ReplayController` the API can pause, resume, re-speed and stop;
- agents for the chosen mode: `precomputed` (recorded decisions, no LLM calls; the default),
  `live` (real models, guarded by the daily budget), or `rules` (deterministic only).
Every run has its own run_id, memory and alerts; runs never see each other (EC-CLK-05).
All runs and API reads share one SQLite connection on the server's event loop, so reads see
live data at once and no two threads ever touch the database.
"""

import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.ingest.bus import BusMessage, EventBus
from app.ingest.clock import ReplayController
from app.ingest.scenario_loader import Scenario, ScenarioError, load_scenario
from app.llm.model_registry import ModelRegistry
from app.llm.provider import LLMProvider
from app.perception.parser_rules import Lexicon
from app.pipeline import Pipeline, run_scenario
from app.property import PropertyConfig
from app.reasoning.agent_runner import AgentRunner
from app.reasoning.agents import Guard, build_live_runner, build_replay_runner
from app.reasoning.precomputed import PrecomputedError, load_precomputed, precomputed_path
from app.reasoning.rules import Rule
from app.settings import Settings
from app.storage import db

logger = logging.getLogger(__name__)

Mode = Literal["precomputed", "live", "rules"]


class RecordingBus(EventBus):
    """An event bus that also stores every message in `run_events` (seq = SSE event id)."""

    def __init__(self, conn: sqlite3.Connection, run_id: int, maxsize: int = 1000) -> None:
        super().__init__(maxsize)
        self.conn = conn
        self.run_id = run_id

    def publish(self, topic: str, payload: Any) -> BusMessage:
        message = super().publish(topic, payload)
        self.conn.execute(
            "INSERT INTO run_events (run_id, seq, topic, payload) VALUES (?, ?, ?, ?)",
            (self.run_id, message.seq, topic, dumps(payload)),
        )
        return message


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


@dataclass
class ScenarioInfo:
    id: str
    title: str
    description: str
    path: Path
    events: int
    precomputed: bool


def discover_scenarios(directory: Path, prop: PropertyConfig) -> dict[str, ScenarioInfo]:
    found: dict[str, ScenarioInfo] = {}
    for path in sorted(directory.glob("*.yaml")):
        try:
            s = load_scenario(path, prop.tz)
        except ScenarioError as exc:
            logger.warning("skipping scenario %s: %s", path.name, exc)
            continue
        found[s.id] = ScenarioInfo(
            s.id,
            s.title,
            s.description or "",
            path,
            len(s.events),
            precomputed_path(s.id).exists(),
        )
    return found


@dataclass
class ActiveRun:
    run_id: int
    scenario_id: str
    mode: Mode
    controller: ReplayController
    bus: RecordingBus
    agents: AgentRunner | None
    note: str | None = None
    pipeline: Pipeline | None = None
    task: asyncio.Task | None = None
    status: str = "running"
    done: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def state(self) -> dict[str, Any]:
        c = self.controller
        return {
            "active": not self.done.is_set(),
            "paused": c.paused,
            "speed": c.speed,
            "current_time": c.current_time.isoformat() if c.current_time else None,
        }


class RunManager:
    def __init__(
        self,
        conn: sqlite3.Connection,
        settings: Settings,
        prop: PropertyConfig,
        lexicon: Lexicon,
        rules: list[Rule],
        scenarios: dict[str, ScenarioInfo],
        *,
        registry: ModelRegistry,
        provider: LLMProvider | None = None,
        guard: Guard | None = None,
    ) -> None:
        self.conn = conn
        self.settings = settings
        self.prop = prop
        self.lexicon = lexicon
        self.rules = rules
        self.scenarios = scenarios
        self.registry = registry
        self.provider = provider
        self.guard = guard
        self.active: dict[int, ActiveRun] = {}

    @property
    def live_available(self) -> bool:
        """A key (or a test provider) and a usable decision model: otherwise a "live" run would
        quietly be rule-based only."""
        has_llm = self.provider is not None or self.settings.llm_enabled
        return has_llm and self.registry.get("decision") is not None

    def running(self) -> int:
        return sum(1 for r in self.active.values() if not r.done.is_set())

    def get(self, run_id: int) -> ActiveRun | None:
        return self.active.get(run_id)

    def start(
        self,
        scenario_id: str,
        mode: Mode = "precomputed",
        speed: float | None = None,
        on_done: Callable[[ActiveRun], None] | None = None,
    ) -> ActiveRun:
        info = self.scenarios[scenario_id]
        scenario = load_scenario(info.path, self.prop.tz)
        agents, note = self._agents(scenario, mode, speed)
        controller = ReplayController(speed)
        run_id = db.create_run(self.conn, scenario.id, scenario.title, mode, controller.speed)
        bus = RecordingBus(self.conn, run_id)
        run = ActiveRun(run_id, scenario.id, mode, controller, bus, agents, note)
        self.active[run_id] = run
        bus.publish("run", {"run_id": run_id, "status": "running", "mode": mode, "note": note})
        self.conn.commit()
        run.task = asyncio.get_running_loop().create_task(self._run(run, scenario, on_done))
        return run

    def _agents(
        self, scenario: Scenario, mode: Mode, speed: float | None
    ) -> tuple[AgentRunner | None, str | None]:
        if mode == "precomputed":
            try:
                store = load_precomputed(scenario.id)
            except PrecomputedError as exc:
                logger.warning("%s", exc)
                return None, "no usable recording for this scenario: rule-based alerts only"
            return build_replay_runner(self.settings, store), None
        if mode == "live":
            runner = build_live_runner(
                self.settings,
                self.conn,
                self.lexicon,
                provider=self.provider,
                registry=self.registry,
                background=speed is not None,  # paced: the replay never waits for the agent
                guard=self.guard,
            )
            return runner, None
        return None, None

    async def _run(
        self, run: ActiveRun, scenario: Scenario, on_done: Callable[[ActiveRun], None] | None
    ) -> None:
        status = "failed"
        try:
            result = await run_scenario(
                self.conn,
                scenario,
                self.prop,
                self.lexicon,
                rules=self.rules,
                controller=run.controller,
                bus=run.bus,
                agents=run.agents,
                mode=run.mode,
                run_id=run.run_id,
                on_pipeline=lambda p: setattr(run, "pipeline", p),
            )
            status = result.status
        except asyncio.CancelledError:
            status = "stopped"
            raise
        except Exception:
            logger.exception("run %s failed", run.run_id)
        finally:
            if run.agents is not None:
                try:
                    await run.agents.aclose()
                except Exception:  # closing must not hide the run's own outcome
                    logger.exception("closing agents of run %s", run.run_id)
            run.status = status
            run.bus.publish("run", {"run_id": run.run_id, "status": status})
            self.conn.commit()
            run.done.set()
            if on_done is not None:
                on_done(run)

    def control(self, run: ActiveRun, action: str, speed: float | None = None) -> None:
        c = run.controller
        if action == "pause":
            c.pause()
        elif action == "resume":
            c.resume()
        elif action == "stop":
            c.stop()
        elif action == "speed":
            c.set_speed(speed)
        status = "stopping" if action == "stop" else "paused" if c.paused else "running"
        run.bus.publish(
            "run", {"run_id": run.run_id, "status": status, "control": action, **run.state}
        )
        self.conn.commit()

    async def seed(self) -> list[int]:
        """Replay every bundled scenario in pre-computed mode (start-up on an empty database)."""
        ids = []
        for scenario_id in self.scenarios:
            run = self.start(scenario_id, "precomputed")
            if run.task is not None:
                await run.task
            ids.append(run.run_id)
        return ids

    async def shutdown(self) -> None:
        for run in self.active.values():
            if not run.done.is_set():
                run.controller.stop()
        tasks = [r.task for r in self.active.values() if r.task and not r.task.done()]
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=5)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        self.conn.commit()
