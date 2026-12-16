"""HTTP API and SSE (Phase 5): a full scenario driven and inspected using only HTTP."""

import asyncio
import dataclasses
import json
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.api.runs import ActiveRun, RecordingBus
from app.api.sse import stream_run
from app.ingest.clock import ReplayController
from app.storage import db
from app.timeutil import to_db
from tests.agents.fakes import FakeLLM
from tests.conftest import SCENARIOS

SECRET = "sk-or-test-do-not-leak-123"


async def no_catalogue() -> list[dict]:
    raise RuntimeError("offline")


@pytest.fixture
def make_client(make_settings):
    def _make(*, seed=False, provider=None, **overrides):
        settings = make_settings(seed_on_startup=seed, sse_heartbeat_s=0.05, **overrides)
        app = create_app(
            settings, web_dist=None, catalogue_fetcher=no_catalogue, llm_provider=provider
        )
        return TestClient(app)

    return _make


LLM = {
    "openrouter_api_key": SECRET,
    "decision_model": "test/decision",
    "summary_model": "test/summary",
    "extraction_model": "test/extract",
    "qa_model": "test/qa",
}


def wait_done(client, run_id, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        info = client.get(f"/api/runs/{run_id}").json()
        if info["status"] != "running":
            return info
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not finish")


def start(client, scenario="night_intrusion", mode="rules", **kw):
    resp = client.post("/api/runs", json={"scenario_id": scenario, "mode": mode, **kw})
    assert resp.status_code == 201, resp.text
    return resp.json()["run_id"]


def sse_events(client, run_id, last=None):
    url = f"/api/runs/{run_id}/stream"
    headers = {"Last-Event-ID": str(last)} if last is not None else {}
    out, current = [], {}
    with client.stream("GET", url, headers=headers) as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        for line in resp.iter_lines():
            if line.startswith("id: "):
                current["id"] = int(line[4:])
            elif line.startswith("event: "):
                current["event"] = line[7:]
            elif line.startswith("data: "):
                current["data"] = json.loads(line[6:])
            elif line == "" and current:
                out.append(current)
                if current.get("event") == "end":
                    break
                current = {}
    return out


# -- start-up, scenarios, runs ------------------------------------------------------------


def test_startup_seeds_every_scenario_from_recordings(make_client) -> None:
    with make_client(seed=True) as c:
        runs = c.get("/api/runs").json()
        bundled = len(list(SCENARIOS.glob("*.yaml")))  # five simulated + the real video clip (P9)
        assert len(runs) == bundled == 6 and {r["status"] for r in runs} == {"completed"}
        assert {r["mode"] for r in runs} == {"precomputed"}
        assert all(r["llm_cost_usd"] == 0 for r in runs)  # replayed, no LLM calls
        mixed = next(r for r in runs if r["scenario_id"] == "mixed_emergency")
        decisions = c.get(f"/api/runs/{mixed['run_id']}/decisions").json()
        assert decisions and {d["source"] for d in decisions} == {"precomputed"}
        summary = c.get("/api/summary", params={"run_id": mixed["run_id"]}).json()
        assert summary["video"]["text"] and summary["windows"]
        scenarios = c.get("/api/scenarios").json()
        assert len(scenarios) == 6 and all(s["precomputed"] for s in scenarios)
        # The video scenario's frames carry their keyframe, and the image is served.
        clip = next(r for r in runs if r["scenario_id"] == "night_car_park")
        frames = c.get("/api/frames", params={"run_id": clip["run_id"]}).json()["items"]
        assert frames and all(f["source"] == "video" and f["image_url"] for f in frames)
        image = c.get(frames[0]["image_url"])
        assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"


def test_ec_api_02_bad_run_requests(make_client) -> None:
    with make_client() as c:
        assert c.post("/api/runs", json={"scenario_id": "nope"}).status_code == 422
        for speed in (0, -1, 99999):
            body = {"scenario_id": "night_intrusion", "speed": speed}
            assert c.post("/api/runs", json=body).status_code == 422
        body = {"scenario_id": "night_intrusion", "mode": "warp"}
        assert c.post("/api/runs", json=body).status_code == 422
        live = {"scenario_id": "night_intrusion", "mode": "live"}
        assert c.post("/api/runs", json=live).status_code == 409  # no key on this server
    with make_client(openrouter_api_key=SECRET) as c:  # a key but no decision model
        assert c.get("/api/status").json()["live_available"] is False
        assert c.post("/api/runs", json=live).status_code == 409


def test_keyframe_route_serves_only_clip_images(make_client) -> None:
    with make_client() as c:
        for path in ("nope/0001.jpg", "../../app/settings.py", "%2e%2e/%2e%2e/.env", "x.txt"):
            assert c.get(f"/api/clips/{path}").status_code == 404, path
        run_id = start(c)
        wait_done(c, run_id)
        frames = c.get("/api/frames", params={"run_id": run_id}).json()["items"]
        assert frames and all(f["image_url"] is None and f["source"] == "sim" for f in frames)


def test_ec_api_01_unknown_ids_are_404(make_client) -> None:
    with make_client() as c:
        assert c.get("/api/alerts").status_code == 404  # no runs yet
        run_id = start(c)
        wait_done(c, run_id)
        for url in (
            "/api/runs/999",
            "/api/runs/999/stream",
            "/api/alerts/999",
            "/api/decisions/999",
            f"/api/entities/X9?run_id={run_id}",
            "/api/frames?run_id=999",
        ):
            assert c.get(url).status_code == 404, url
        assert c.patch("/api/alerts/999", json={"action": "acknowledge"}).status_code == 404


def test_ec_clk_05_two_runs_at_once_are_isolated(make_client) -> None:
    with make_client() as c:
        a, b = start(c), start(c)
        info_a, info_b = wait_done(c, a), wait_done(c, b)
        assert a != b and info_a["alerts"] == info_b["alerts"] > 0
        ents_a = c.get("/api/entities", params={"run_id": a}).json()["items"]
        ents_b = c.get("/api/entities", params={"run_id": b}).json()["items"]
        assert [e["entity_id"] for e in ents_a] == [e["entity_id"] for e in ents_b]


# -- SSE -----------------------------------------------------------------------------------


def test_sse_stream_is_ordered_and_ends_with_the_status(make_client) -> None:
    with make_client() as c:
        run_id = start(c)
        events = sse_events(c, run_id)
        ids = [e["id"] for e in events if "id" in e]
        assert ids == list(range(1, len(ids) + 1))  # gapless, ordered
        topics = {e["event"] for e in events}
        assert {"run", "frame", "telemetry", "log", "alert", "end"} <= topics
        assert events[-1] == {"event": "end", "data": {"run_id": run_id, "status": "completed"}}
        loiter = [e for e in events if e["event"] == "log" and "loitering" in e["data"]["text"]]
        assert (
            loiter
            and loiter[0]["data"]["text"] == "ALERT HIGH: Person loitering at main gate, 00:01."
        )


def test_ec_api_04_reconnect_with_last_event_id_replays_from_db(make_client) -> None:
    with make_client() as c:
        run_id = start(c)
        full = sse_events(c, run_id)
        resumed = sse_events(c, run_id, last=5)
        assert [e.get("id") for e in resumed][:2] == [6, 7]
        assert [e.get("id") for e in resumed] == [e.get("id") for e in full][5:]


def test_ec_api_06_slow_consumer_gets_every_event() -> None:
    """A subscriber whose queue overflows has the gap filled from run_events; nothing is lost."""

    async def go():
        conn = db.connect(":memory:")
        run_id = db.create_run(conn, "s", "S", "rules", None)
        bus = RecordingBus(conn, run_id, maxsize=2)
        run = ActiveRun(run_id, "s", "rules", ReplayController(), bus, None)
        gen = stream_run(conn, run_id, run, 0, heartbeat_s=0.01)
        assert await gen.__anext__() == ": heartbeat\n\n"  # subscribed, nothing yet
        for i in range(10):
            bus.publish("alert" if i % 3 == 0 else "frame", {"i": i})
        run.done.set()
        chunks = [chunk async for chunk in gen]
        conn.close()
        return chunks

    chunks = asyncio.run(go())
    ids = [int(c.split("\n")[0][4:]) for c in chunks if c.startswith("id: ")]
    assert ids == list(range(1, 11))
    assert chunks[-1].startswith("event: end")


# -- frame index, events, alerts, entities --------------------------------------------------


def test_frames_queries_pagination_and_errors(make_client) -> None:
    with make_client() as c:
        run_id = start(c, "repeat_vehicle")
        wait_done(c, run_id)
        trucks = c.get("/api/frames", params={"run_id": run_id, "object": "truck"}).json()
        assert trucks["count"] == 4 and all("F150" in f["description"] for f in trucks["items"])
        page = c.get("/api/frames", params={"run_id": run_id, "limit": 2}).json()
        assert page["count"] == 2 and page["next_offset"] == 2
        last = c.get("/api/frames", params={"run_id": run_id, "limit": 50}).json()
        assert last["next_offset"] is None
        # EC-DB-02: FTS syntax in user text is quoted away (all words must match), never an error.
        tricky = c.get("/api/frames", params={"run_id": run_id, "q": 'van" OR NEAR(*'})
        assert tricky.status_code == 200 and tricky.json()["count"] == 0
        vans = c.get("/api/frames", params={"run_id": run_id, "q": "white van"}).json()
        assert vans["count"] == 4  # 21:30, 21:50, 22:40, 23:10
        bad = {"run_id": run_id, "start": "2026-12-15T23:00:00", "end": "2026-12-15T12:00:00"}
        assert c.get("/api/frames", params=bad).status_code == 422  # EC-DB-04
        assert c.get("/api/frames", params={"start": "yesterday"}).status_code == 422
        assert c.get("/api/frames", params={"object": "spaceship"}).status_code == 422
        assert c.get("/api/frames", params={"limit": 5000}).status_code == 422  # EC-DB-05
        # Naive times are property-local: 12:00-12:30 IST holds the two noon frames.
        noon = {"run_id": run_id, "start": "2026-12-15T12:00:00", "end": "2026-12-15T12:30:00"}
        assert c.get("/api/frames", params=noon).json()["count"] == 2


def test_events_and_entities(make_client) -> None:
    with make_client() as c:
        run_id = start(c, "repeat_vehicle")
        wait_done(c, run_id)
        log = c.get("/api/events", params={"run_id": run_id}).json()
        texts = [e["text"] for e in log["items"]]
        assert "ALERT LOW: Blue Ford F150 entered twice today." in texts
        alerts_only = c.get("/api/events", params={"run_id": run_id, "kind": "alert"}).json()
        assert alerts_only["items"] and {e["kind"] for e in alerts_only["items"]} == {"alert"}
        ents = c.get("/api/entities", params={"run_id": run_id}).json()["items"]
        f150 = next(e for e in ents if "F150" in e["label"])
        assert f150["visits_today"] == 2 and f150["allow_listed"]
        detail = c.get(f"/api/entities/{f150['entity_id']}", params={"run_id": run_id}).json()
        assert detail["visits_today"] == 2 and detail["alerts"]


def test_ec_alert_09_lifecycle_over_http(make_client) -> None:
    with make_client() as c:
        run_id = start(c)
        wait_done(c, run_id)
        alerts = c.get("/api/alerts", params={"run_id": run_id}).json()["items"]
        open_ = [a for a in alerts if a["status"] != "resolved"]
        resolved = [a for a in alerts if a["status"] == "resolved"]
        assert resolved
        if open_:
            aid = open_[0]["alert_id"]
            assert (
                c.patch(f"/api/alerts/{aid}", json={"action": "acknowledge"}).json()["status"]
                == "acknowledged"
            )
        aid = resolved[0]["alert_id"]
        resp = c.patch(f"/api/alerts/{aid}", json={"action": "acknowledge"})
        assert resp.status_code == 409  # resolve -> acknowledge is illegal
        assert c.patch(f"/api/alerts/{aid}", json={"action": "delete"}).status_code == 422
        detail = c.get(f"/api/alerts/{aid}").json()
        assert detail["status"] == "resolved" and detail["run_id"] == run_id


def test_resolving_an_alert_of_a_running_run_goes_through_its_pipeline(make_client) -> None:
    with make_client() as c:
        run_id = start(c, speed=600)  # paced: still running while we act
        deadline = time.monotonic() + 10
        alert = None
        while time.monotonic() < deadline and alert is None:
            items = c.get("/api/alerts", params={"run_id": run_id}).json()["items"]
            alert = next((a for a in items if a["status"] != "resolved"), None)
            time.sleep(0.02)
        assert alert is not None
        resp = c.patch(
            f"/api/alerts/{alert['alert_id']}", json={"action": "resolve", "note": "guard checked"}
        )
        assert resp.status_code == 200 and resp.json()["status"] == "resolved"
        wait_done(c, run_id, timeout=30)
        final = c.get(f"/api/alerts/{alert['alert_id']}").json()
        assert final["status"] == "resolved" and final["note"] == "guard checked"
        log = c.get("/api/events", params={"run_id": run_id, "kind": "alert_resolved"}).json()
        assert any("guard checked" in e["text"] for e in log["items"])


def test_run_controls(make_client) -> None:
    with make_client() as c:
        run_id = start(c, speed=1)  # real time: minutes long
        paused = c.post(f"/api/runs/{run_id}/control", json={"action": "pause"}).json()
        assert paused["live"]["paused"] is True
        resumed = c.post(f"/api/runs/{run_id}/control", json={"action": "resume"}).json()
        assert resumed["live"]["paused"] is False
        faster = c.post(f"/api/runs/{run_id}/control", json={"action": "speed", "speed": 50})
        assert faster.json()["live"]["speed"] == 50
        assert c.post(f"/api/runs/{run_id}/control", json={"action": "speed"}).status_code == 422
        c.post(f"/api/runs/{run_id}/control", json={"action": "stop"})
        assert wait_done(c, run_id)["status"] == "stopped"
        again = c.post(f"/api/runs/{run_id}/control", json={"action": "pause"})
        assert again.status_code == 409


# -- agents over HTTP -----------------------------------------------------------------------


def test_live_run_and_decision_trace(make_client) -> None:
    fake = FakeLLM()
    with make_client(provider=fake, **LLM) as c:
        run_id = start(c, mode="live")
        info = wait_done(c, run_id)
        assert info["status"] == "completed" and info["mode"] == "live"
        decisions = c.get(f"/api/runs/{run_id}/decisions").json()
        loiter = next(d for d in decisions if d["rule_id"] == "R-LOITER-NIGHT")
        trace = c.get(f"/api/decisions/{loiter['id']}").json()
        assert trace["status"] == "ok" and trace["tool_trace"]
        assert len(trace["llm_calls"]) == 2 and trace["source"] == "live"
        alert = c.get(f"/api/alerts/{loiter['alert_id']}").json()
        assert alert["rationale"] and alert["recommendation"]


def test_qa_over_http(make_client) -> None:
    with make_client(provider=FakeLLM(), **LLM) as c:
        empty = c.post("/api/ask", json={"question": "Anything?"}).json()
        assert empty["status"] == "no_data"  # EC-QA-05: no runs, no LLM call
        run_id = start(c)
        wait_done(c, run_id)
        answer = c.post("/api/ask", json={"question": "What objects were in the video?"}).json()
        assert answer["status"] == "ok" and answer["citations"] and answer["run_id"] == run_id
        assert c.post("/api/ask", json={"question": "x" * 5000}).status_code == 413  # EC-QA-06
        assert c.post("/api/ask", json={"question": ""}).status_code == 422
        assert c.post("/api/ask", json={"question": "hi", "run_id": 999}).status_code == 404


def test_ec_qa_07_ec_api_09_question_limits_per_client(make_client) -> None:
    with make_client(provider=FakeLLM(), ask_per_client_per_day=1, **LLM) as c:
        start(c)
        q = {"question": "What happened?"}
        assert c.post("/api/ask", json=q).status_code == 200
        # Without trusted proxies, a forged X-Forwarded-For doesn't make a new client.
        forged = c.post("/api/ask", json=q, headers={"X-Forwarded-For": "1.2.3.4"})
        assert forged.status_code == 429
    with make_client(
        provider=FakeLLM(), ask_per_client_per_day=1, trusted_proxy_hops=1, **LLM
    ) as c:
        start(c)
        a = c.post("/api/ask", json=q, headers={"X-Forwarded-For": "9.9.9.9, 10.0.0.1"})
        b = c.post("/api/ask", json=q, headers={"X-Forwarded-For": "9.9.9.9, 10.0.0.2"})
        again = c.post("/api/ask", json=q, headers={"X-Forwarded-For": "1.1.1.1, 10.0.0.1"})
        # The proxy-added (rightmost) entry identifies the client; client-written ones don't.
        assert (a.status_code, b.status_code, again.status_code) == (200, 200, 429)


def test_ec_api_09_platform_client_ip_header(make_client) -> None:
    """Railway's proxy sets X-Real-IP; with CLIENT_IP_HEADER it identifies the client, and a
    forged X-Forwarded-For changes nothing."""
    settings = {"ask_per_client_per_day": 1, "client_ip_header": "X-Real-IP", **LLM}
    with make_client(provider=FakeLLM(), **settings) as c:
        start(c)
        q = {"question": "What happened?"}
        first = c.post("/api/ask", json=q, headers={"X-Real-IP": "203.0.113.5"})
        forged = c.post(
            "/api/ask", json=q, headers={"X-Real-IP": "203.0.113.5", "X-Forwarded-For": "1.2.3.4"}
        )
        other = c.post("/api/ask", json=q, headers={"X-Real-IP": "198.51.100.7"})
        assert (first.status_code, forged.status_code, other.status_code) == (200, 429, 200)


def test_ec_api_08_budget_spent_refuses_live_and_questions(make_client) -> None:
    with make_client(provider=FakeLLM(), daily_llm_budget_usd=1.0, **LLM) as c:
        run_id = start(c)
        wait_done(c, run_id)
        conn = c.app.state.api.conn
        conn.execute(
            "INSERT INTO llm_calls (t, workload, status, cost_usd) VALUES (?, 'qa', 'ok', 1.5)",
            (to_db(datetime.now(UTC)),),
        )
        assert c.get("/api/status").json()["budget_reached"] is True
        live = c.post("/api/runs", json={"scenario_id": "night_intrusion", "mode": "live"})
        assert live.status_code == 429 and "pre-computed" in live.json()["detail"]
        assert c.post("/api/ask", json={"question": "hi"}).status_code == 429
        assert start(c, mode="precomputed")  # still works


def test_ec_api_08_budget_hit_mid_run_continues_rules_only(make_client) -> None:
    """Every call costs $1 and the budget is $1.5: after the second call the guard refuses the
    rest, the run still completes, and every template alert is there."""

    class Pricey(FakeLLM):
        async def complete(self, request):
            response = await super().complete(request)
            return dataclasses.replace(response, cost=1.0)

    with make_client() as c:
        baseline = wait_done(c, start(c, "mixed_emergency"))
    with make_client(provider=Pricey(), daily_llm_budget_usd=1.5, **LLM) as c:
        run_id = start(c, "mixed_emergency", mode="live")
        info = wait_done(c, run_id)
        assert info["status"] == "completed" and info["alerts"] >= baseline["alerts"]
        statuses = [
            r["status"]
            for r in c.app.state.api.conn.execute(
                "SELECT status FROM llm_calls WHERE run_id = ?", (run_id,)
            )
        ]
        assert statuses[:2] == ["ok", "ok"] and set(statuses[2:]) == {"credits"}


def test_i5_no_response_or_event_contains_the_key(make_client) -> None:
    with make_client(seed=True, provider=FakeLLM(), **LLM) as c:
        run_id = start(c, mode="live")
        wait_done(c, run_id)
        bodies = [
            c.get(url).text
            for url in (
                "/healthz",
                "/api/status",
                "/api/scenarios",
                "/api/runs",
                f"/api/runs/{run_id}",
                f"/api/runs/{run_id}/decisions",
                f"/api/alerts?run_id={run_id}",
                f"/api/events?run_id={run_id}",
                f"/api/frames?run_id={run_id}",
                f"/api/summary?run_id={run_id}",
                "/api/runs/999",
                "/openapi.json",
            )
        ]
        bodies.append(c.post("/api/ask", json={"question": "What happened?"}).text)
        bodies.append(json.dumps(sse_events(c, run_id)))
        assert all(SECRET not in body for body in bodies)
