"""Offline video adapter (architecture D4, task P9): a real clip becomes an ordinary scenario.

    video --ffmpeg--> keyframes every N s --vision model--> one-line captions
          --> frames (description + image_ref, source "video") + synthetic telemetry --> YAML

The result replays through the normal pipeline like any simulated scenario: the lexicon parser
reads the captions, rules and agents work on them, and the dashboard shows the keyframes.

Captions are cached by image hash, prompt version and model in `captions.json` next to the
keyframes, so re-running the adapter (for example with another start time) costs nothing.

Telemetry is synthetic: the drone hovers over one zone of the demo property, with the clock
starting at `--start`. That choice decides which time-window rules can fire, so the generated
scenario says so in its description.

Usage (needs OPENROUTER_API_KEY and ffmpeg on PATH):

    python -m app.ingest.video_adapter clip.mp4 --id real_clip --model anthropic/claude-haiku-5.5 \\
        --start 2026-12-15T23:58:00 --zone driveway --every 2 \\
        --source-url https://... --licence "CC BY 4.0, Author"
"""

import argparse
import asyncio
import base64
import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from app.clips import CLIPS_DIR, PREFIX
from app.llm.model_router import ModelRouter
from app.llm.prompts import vision as prompt
from app.llm.provider import LLMProvider, LLMRequest, system
from app.llm.response_validator import complete_validated, strict_schema_for
from app.property import PropertyConfig

MAX_FRAMES = 60
DEFAULT_EVERY_S = 2.0
DEFAULT_WIDTH = 640


class VideoError(RuntimeError):
    """The clip can't be read or ffmpeg is missing."""


class Caption(BaseModel):
    description: str = Field(max_length=300)
    objects_visible: bool


CAPTION_SCHEMA = strict_schema_for(Caption)


@dataclass(frozen=True)
class Keyframe:
    index: int  # 1-based, matches the file name
    offset_s: float  # seconds from the start of the clip
    path: Path


@dataclass
class CaptionResult:
    keyframe: Keyframe
    description: str
    status: str  # ok | cached | failed
    error: str | None = None


@dataclass
class AdapterReport:
    results: list[CaptionResult] = field(default_factory=list)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if r.status == "failed")

    @property
    def cached(self) -> int:
        return sum(1 for r in self.results if r.status == "cached")


# -- keyframes -------------------------------------------------------------------------


def _tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise VideoError(f"{name} not found on PATH; install ffmpeg to use the video adapter")
    return path


def probe_duration(video: Path) -> float:
    out = subprocess.run(
        [_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
         str(video)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    try:
        return float(out.stdout.strip())
    except ValueError as exc:
        raise VideoError(f"cannot read {video}: {out.stderr.strip()[:200]}") from exc


def extract_keyframes(
    video: Path,
    out_dir: Path,
    *,
    every_s: float = DEFAULT_EVERY_S,
    width: int = DEFAULT_WIDTH,
    max_frames: int = MAX_FRAMES,
) -> list[Keyframe]:
    """One JPEG every `every_s` seconds (the first at 0 s), scaled to `width` pixels wide."""
    if every_s <= 0:
        raise ValueError("every_s must be positive")
    if not video.is_file():
        raise VideoError(f"{video} does not exist")
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.jpg"):
        old.unlink()
    result = subprocess.run(
        [_tool("ffmpeg"), "-v", "error", "-y", "-i", str(video),
         "-vf", f"fps=1/{every_s},scale={width}:-2", "-frames:v", str(max_frames),
         "-q:v", "4", str(out_dir / "%04d.jpg")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if result.returncode != 0:
        raise VideoError(f"ffmpeg failed on {video}: {result.stderr.strip()[:300]}")
    files = sorted(out_dir.glob("*.jpg"))
    if not files:
        raise VideoError(f"ffmpeg produced no frames from {video}")
    return [Keyframe(i, (i - 1) * every_s, p) for i, p in enumerate(files, start=1)]


# -- captions -------------------------------------------------------------------------


def image_message(text: str, jpeg: bytes) -> dict[str, Any]:
    url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": url}},
        ],
    }


def cache_key(jpeg: bytes, model: str) -> str:
    return f"{hashlib.sha256(jpeg).hexdigest()}:{prompt.VERSION}:{model}"


class Captioner:
    def __init__(
        self, provider: LLMProvider, router: ModelRouter, cache_path: Path | None = None
    ) -> None:
        self.provider = provider
        self.router = router
        self.cache_path = cache_path
        self.cache: dict[str, str] = {}
        if cache_path is not None and cache_path.is_file():
            self.cache = json.loads(cache_path.read_text(encoding="utf-8"))

    def save(self) -> None:
        if self.cache_path is not None:
            text = json.dumps(self.cache, indent=1, sort_keys=True)
            self.cache_path.write_text(text + "\n", encoding="utf-8")

    async def caption(self, frame: Keyframe, duration_s: float) -> CaptionResult:
        inv = self.router.start("vision")
        if inv is None:
            return CaptionResult(frame, "", "failed", "no vision model configured")
        jpeg = frame.path.read_bytes()
        key = cache_key(jpeg, inv.model)
        if key in self.cache:
            return CaptionResult(frame, self.cache[key], "cached")
        text = prompt.USER.format(index=frame.index, duration_s=duration_s, offset_s=frame.offset_s)
        request = LLMRequest(
            model=inv.model,
            messages=[system(prompt.SYSTEM), image_message(text, jpeg)],
            workload="vision",
            response_schema=CAPTION_SCHEMA,
            max_output_tokens=inv.config.max_output_tokens,
            temperature=inv.config.temperature,
        )
        try:
            result = await complete_validated(self.provider, request, Caption)
        except Exception as exc:  # LLMError, budget guard, network: this frame gets no caption
            return CaptionResult(frame, "", "failed", str(exc)[:200])
        if result.value is None:
            return CaptionResult(frame, "", "failed", result.error)
        description = " ".join(result.value.description.split())
        self.cache[key] = description
        return CaptionResult(frame, description, "ok")


async def caption_all(
    captioner: Captioner,
    frames: list[Keyframe],
    duration_s: float,
    progress: Callable[[CaptionResult], Awaitable[None] | None] | None = None,
    *,
    stop_after_failures: int = 3,
) -> AdapterReport:
    """Caption every frame in order. After `stop_after_failures` failures in a row the rest are
    marked failed without a call: the cause (routing, credits, budget) won't fix itself."""
    report = AdapterReport()
    streak = 0
    try:
        for frame in frames:  # one at a time: a short clip, and the budget guard stays exact
            if stop_after_failures and streak >= stop_after_failures:
                result = CaptionResult(frame, "", "failed", "skipped after repeated failures")
            else:
                result = await captioner.caption(frame, duration_s)
                streak = streak + 1 if result.status == "failed" else 0
            report.results.append(result)
            if progress is not None:
                maybe = progress(result)
                if maybe is not None:
                    await maybe
    finally:
        captioner.save()
    return report


# -- scenario ---------------------------------------------------------------------------


def zone_centre(prop: PropertyConfig, zone_id: str) -> tuple[float, float]:
    for zone in prop.zones:
        if zone.id == zone_id:
            lats = [p[0] for p in zone.polygon]
            lons = [p[1] for p in zone.polygon]
            return round(sum(lats) / len(lats), 6), round(sum(lons) / len(lons), 6)
    known = ", ".join(z.id for z in prop.zones)
    raise ValueError(f"unknown zone '{zone_id}' (known: {known})")


def build_scenario(
    report: AdapterReport,
    *,
    scenario_id: str,
    title: str,
    start: datetime,
    zone_id: str,
    prop: PropertyConfig,
    image_dir: str,
    source: dict[str, Any],
    drone_id: str = "dock-01",
    battery_start: float = 80.0,
) -> dict[str, Any]:
    """Scenario data in the loader's format. Frames without a caption keep an empty description
    (indexed, but nothing detected)."""
    lat, lon = zone_centre(prop, zone_id)
    zone_name = next(z.name for z in prop.zones if z.id == zone_id)
    base_date = start.date()
    events: list[dict[str, Any]] = []
    for r in report.results:
        t = start + timedelta(seconds=r.keyframe.offset_s)
        when = {"t": t.strftime("%H:%M:%S")}
        if (day := (t.date() - base_date).days) > 0:
            when["day"] = day
        battery = round(battery_start - 0.05 * (r.keyframe.index - 1), 2)
        events.append(
            {
                **when,
                "telemetry": {
                    "lat": lat, "lon": lon, "alt_m": 35, "heading_deg": 0,
                    "battery_pct": battery, "gps_fix": "3D", "zone_hint": zone_id,
                },
            }
        )  # fmt: skip
        events.append(
            {
                **when,
                "frame": {
                    "frame_id": r.keyframe.index,
                    "description": r.description,
                    "image_ref": f"{image_dir}/{r.keyframe.path.name}",
                    "source": "video",
                },
            }
        )
    duration = report.results[-1].keyframe.offset_s if report.results else 0
    return {
        "id": scenario_id,
        "title": title,
        "description": (
            f"A real {duration:.0f} s video clip, captioned by a vision model every "
            f"{source.get('every_s', DEFAULT_EVERY_S):g} s. Telemetry is synthetic: the drone "
            f"hovers over the {zone_name} from {start.strftime('%H:%M')}."
        ),
        "drone_id": drone_id,
        "base_date": base_date.isoformat(),
        "timezone": str(start.tzinfo) if start.tzinfo else None,
        "source_video": source,
        "events": events,
    }


def write_scenario(data: dict[str, Any], path: Path) -> None:
    header = (
        "# Generated by app/ingest/video_adapter.py from a real video clip; do not edit by hand.\n"
        "# Re-run the adapter to change it (captions are cached, so that costs nothing).\n"
    )
    body = yaml.safe_dump(
        {k: v for k, v in data.items() if v is not None},
        sort_keys=False, allow_unicode=True, width=110,
    )  # fmt: skip
    path.write_text(header + body, encoding="utf-8")


# -- CLI --------------------------------------------------------------------------------


async def _main(argv: list[str]) -> int:
    from app.property import load_property_config
    from app.reasoning.agents import _provider, checked_registry
    from app.settings import Settings
    from app.storage import db

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("video", type=Path)
    p.add_argument("--id", default="real_clip")
    p.add_argument("--title", default="Real video clip")
    p.add_argument("--model", help="vision model ID (default: VISION_MODEL)")
    p.add_argument("--start", required=True, help="clock time of the first frame, ISO 8601")
    p.add_argument("--zone", default="driveway", help="zone the drone hovers over")
    p.add_argument("--every", type=float, default=DEFAULT_EVERY_S, help="seconds between frames")
    p.add_argument("--max-frames", type=int, default=30)
    p.add_argument("--width", type=int, default=DEFAULT_WIDTH)
    p.add_argument("--source-url", default="")
    p.add_argument("--licence", default="")
    p.add_argument("--max-usd", type=float, default=0.25, help="stop captioning past this spend")
    args = p.parse_args(argv)

    settings = Settings(**({"vision_model": args.model} if args.model else {}))
    if not settings.llm_enabled or not settings.vision_model:
        print("error: needs OPENROUTER_API_KEY and a vision model (--model)", file=sys.stderr)
        return 2
    prop = load_property_config(settings.property_config_path)
    start = datetime.fromisoformat(args.start)
    if start.tzinfo is None:
        start = start.replace(tzinfo=prop.tz)
    zone_centre(prop, args.zone)  # fail fast on a bad zone

    out_dir = CLIPS_DIR / args.id
    frames = extract_keyframes(
        args.video, out_dir, every_s=args.every, width=args.width, max_frames=args.max_frames
    )
    duration = probe_duration(args.video)
    print(f"{len(frames)} keyframes from a {duration:.1f} s clip -> {out_dir}")

    conn = db.connect(":memory:")
    spent = 0.0

    def guard() -> str | None:
        nonlocal spent
        spent = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls").fetchone()[0]
        return f"spend cap ${args.max_usd} reached" if spent >= args.max_usd else None

    provider, client = _provider(settings, conn, None, guard)
    # Checked against the catalogue: drops `temperature` for models that don't accept it, which
    # otherwise makes OpenRouter find no provider (Phase 3 live finding).
    registry = await checked_registry(settings)
    captioner = Captioner(provider, ModelRouter(registry), out_dir / "captions.json")

    def show(r: CaptionResult) -> None:
        mark = {"ok": " ", "cached": "=", "failed": "!"}[r.status]
        print(f"{mark} {r.keyframe.offset_s:6.1f}s  {r.description or r.error}")

    try:
        report = await caption_all(captioner, frames, duration, show)
    finally:
        if client is not None:
            await client.aclose()
    guard()
    source = {
        "file": args.video.name,
        "url": args.source_url,
        "licence": args.licence,
        "duration_s": round(duration, 1),
        "every_s": args.every,
        "caption_model": settings.vision_model,
        "caption_prompt": prompt.VERSION,
    }
    data = build_scenario(
        report, scenario_id=args.id, title=args.title, start=start, zone_id=args.zone,
        prop=prop, image_dir=f"{PREFIX}{args.id}", source=source,
    )  # fmt: skip
    path = CLIPS_DIR.parent / f"{args.id}.yaml"
    write_scenario(data, path)
    print(
        f"wrote {path} ({len(frames)} frames, {report.cached} cached, {report.failed} failed, "
        f"${spent:.4f})"
    )
    return 1 if report.failed * 2 > len(frames) else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
