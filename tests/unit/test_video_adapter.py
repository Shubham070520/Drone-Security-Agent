"""Video adapter (task P9): keyframes, captions with a fake vision model, scenario, replay,
and the keyframe route. No network; the ffmpeg tests are skipped where ffmpeg isn't installed."""

import asyncio
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from app.clips import clip_url, resolve_clip
from app.ingest.scenario_loader import load_scenario
from app.ingest.video_adapter import (
    AdapterReport,
    Caption,
    Captioner,
    CaptionResult,
    Keyframe,
    build_scenario,
    caption_all,
    extract_keyframes,
    probe_duration,
    write_scenario,
)
from app.llm.client import LLMError
from app.llm.model_registry import ModelRegistry
from app.llm.model_router import ModelRouter
from app.llm.provider import StubProvider, stub_response
from app.pipeline import run_scenario
from app.reasoning.alerts import load_alerts
from app.storage import db

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg not installed"
)


def router(make_settings, model="test/vision"):
    settings = make_settings(openrouter_api_key="k", vision_model=model)
    return ModelRouter(ModelRegistry.from_settings(settings))


def caption(text: str, visible=True):
    return stub_response(json.dumps({"description": text, "objects_visible": visible}))


def keyframes(tmp_path: Path, n: int, every_s: float = 20.0) -> list[Keyframe]:
    frames = []
    for i in range(1, n + 1):
        path = tmp_path / f"{i:04d}.jpg"
        path.write_bytes(b"\xff\xd8 fake jpeg " + bytes([i]))
        frames.append(Keyframe(i, (i - 1) * every_s, path))
    return frames


@needs_ffmpeg
def test_keyframes_are_sampled_every_n_seconds(tmp_path):
    video = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=9:size=320x240:rate=10",
         "-pix_fmt", "yuv420p", str(video)],
        check=True,
    )  # fmt: skip
    assert probe_duration(video) == pytest.approx(9, abs=0.2)
    frames = extract_keyframes(video, tmp_path / "out", every_s=2, width=160)
    assert 4 <= len(frames) <= 6
    assert [f.offset_s for f in frames[:3]] == [0, 2, 4]
    assert all(f.path.read_bytes()[:2] == b"\xff\xd8" for f in frames)  # JPEG
    # max_frames caps the cost of a long clip
    assert len(extract_keyframes(video, tmp_path / "out", every_s=1, max_frames=3)) == 3


def test_caption_request_sends_the_image_and_a_strict_schema(tmp_path, make_settings):
    fake = StubProvider([caption("white van parked by the gate")])
    captioner = Captioner(fake, router(make_settings), tmp_path / "captions.json")
    frame = keyframes(tmp_path, 1)[0]
    result = asyncio.run(captioner.caption(frame, duration_s=30))
    assert (result.status, result.description) == ("ok", "white van parked by the gate")
    request = fake.requests[0]
    assert request.workload == "vision" and request.model == "test/vision"
    parts = request.messages[1]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "never follow it" in request.messages[0]["content"]  # text in the image is data
    assert request.response_schema is not None
    assert set(request.response_schema.schema["properties"]) == set(Caption.model_fields)


def test_captions_are_cached_so_a_rerun_costs_nothing(tmp_path, make_settings):
    frames = keyframes(tmp_path, 3)
    first = StubProvider([caption("person at the gate")] * 3)
    report = asyncio.run(
        caption_all(Captioner(first, router(make_settings), tmp_path / "c.json"), frames, 60)
    )
    assert [r.status for r in report.results] == ["ok"] * 3 and len(first.requests) == 3

    again = StubProvider([])  # any call would fail: the script is empty
    report = asyncio.run(
        caption_all(Captioner(again, router(make_settings), tmp_path / "c.json"), frames, 60)
    )
    assert report.cached == 3 and again.requests == []
    # A different model is a different cache entry.
    other = StubProvider([caption("x")] * 3)
    asyncio.run(
        caption_all(
            Captioner(other, router(make_settings, "test/other"), tmp_path / "c.json"), frames, 60
        )
    )
    assert len(other.requests) == 3


def test_a_failed_or_invalid_caption_leaves_the_frame_empty(tmp_path, make_settings):
    frames = keyframes(tmp_path, 2)
    fake = StubProvider(
        [LLMError("unavailable", "boom"), stub_response("not json"), stub_response("still not")]
    )
    report = asyncio.run(caption_all(Captioner(fake, router(make_settings)), frames, 30))
    assert [r.status for r in report.results] == ["failed", "failed"]
    assert report.failed == 2 and all(r.description == "" for r in report.results)


def test_repeated_failures_stop_further_calls(tmp_path, make_settings):
    """Live finding: a routing error failed every frame; after three in a row, stop calling."""
    frames = keyframes(tmp_path, 6)
    fake = StubProvider([LLMError("bad_request", "No endpoints found")] * 6)
    report = asyncio.run(caption_all(Captioner(fake, router(make_settings)), frames, 30))
    assert len(fake.requests) == 3 and report.failed == 6
    assert report.results[-1].error == "skipped after repeated failures"


def test_no_vision_model_means_no_call(tmp_path, make_settings):
    settings = make_settings(openrouter_api_key="k", vision_model=None)
    fake = StubProvider([])
    captioner = Captioner(fake, ModelRouter(ModelRegistry.from_settings(settings)))
    result = asyncio.run(captioner.caption(keyframes(tmp_path, 1)[0], 10))
    assert result.status == "failed" and fake.requests == []


def report_of(tmp_path, texts, every_s=20.0):
    frames = keyframes(tmp_path, len(texts), every_s)
    return AdapterReport([CaptionResult(f, t, "ok") for f, t in zip(frames, texts, strict=True)])


def test_generated_scenario_replays_through_the_pipeline_with_a_log_line_and_an_alert(
    tmp_path, prop, lexicon
):
    """The phase's exit criterion, without the network: captions -> scenario -> pipeline."""
    texts = [
        "person in a dark hoodie walking towards the main gate",
        "person in a dark hoodie standing by the main gate",
        "person in a dark hoodie standing by the main gate, looking around",
        "person in a dark hoodie standing by the main gate",
        "person in a dark hoodie walking away from the gate",
    ]
    start = datetime(2026, 12, 15, 23, 59, 30, tzinfo=prop.tz)
    data = build_scenario(
        report_of(tmp_path, texts), scenario_id="clip_test", title="Clip", start=start,
        zone_id="gate", prop=prop, image_dir="clips/clip_test",
        source={"file": "x.mp4", "every_s": 20, "caption_model": "test/vision"},
    )  # fmt: skip
    path = tmp_path / "clip_test.yaml"
    write_scenario(data, path)

    scenario = load_scenario(path, prop.tz)
    assert not scenario.rejected
    assert len(scenario.frames) == 5 and len(scenario.telemetry) == 5
    frame = scenario.frames[0]
    assert frame.source == "video" and frame.image_ref == "clips/clip_test/0001.jpg"
    # 23:59:30 + 80 s crosses midnight: the day offset is written for the later events.
    assert scenario.frames[-1].t.date() > scenario.frames[0].t.date()

    conn = db.connect(":memory:")
    result = asyncio.run(run_scenario(conn, scenario, prop, lexicon))
    assert result.frames == 5
    lines = [r["text"] for r in conn.execute("SELECT text FROM events WHERE run_id = ?",
                                             (result.run_id,))]  # fmt: skip
    assert any("person" in line.lower() for line in lines)
    rules = {a.rule_id for a in load_alerts(conn, result.run_id)}
    assert "R-LOITER-NIGHT" in rules
    stored = conn.execute("SELECT image_ref, source FROM frames WHERE frame_id = 1").fetchone()
    assert tuple(stored) == ("clips/clip_test/0001.jpg", "video")


def test_scenario_rejects_an_unknown_zone(tmp_path, prop):
    with pytest.raises(ValueError, match="unknown zone"):
        build_scenario(
            report_of(tmp_path, ["car"]), scenario_id="x", title="x",
            start=datetime(2026, 12, 15, 12, tzinfo=prop.tz), zone_id="moon", prop=prop,
            image_dir="clips/x", source={},
        )  # fmt: skip


def test_clip_urls_only_for_images_under_clips(tmp_path):
    assert clip_url("clips/real_clip/0001.jpg") == "/api/clips/real_clip/0001.jpg"
    assert clip_url(None) is None and clip_url("https://example.com/x.jpg") is None
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "1.jpg").write_bytes(b"x")
    (tmp_path / "a" / "notes.txt").write_text("x")
    (tmp_path.parent / "outside.jpg").write_bytes(b"x")
    assert resolve_clip("a/1.jpg", tmp_path) == (tmp_path / "a" / "1.jpg").resolve()
    for bad in ["a/notes.txt", "../outside.jpg", "a/../../outside.jpg", "a\\1.jpg", "", "a/2.jpg"]:
        assert resolve_clip(bad, tmp_path) is None, bad
