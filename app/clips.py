"""Keyframe images of video scenarios (task P9): where they live and how they are served.

A frame's `image_ref` is a path relative to `scenarios/`, such as `clips/real_clip/0003.jpg`.
Only images under `scenarios/clips/` are served, at `/api/clips/...`; any other reference is kept
in the index but has no URL.
"""

from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
CLIPS_DIR = ROOT / "scenarios" / "clips"
PREFIX = "clips/"
IMAGE_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def clip_url(image_ref: str | None) -> str | None:
    if not image_ref or not image_ref.startswith(PREFIX):
        return None
    return "/api/" + quote(image_ref)


def resolve_clip(path: str, base: Path = CLIPS_DIR) -> Path | None:
    """The file for `/api/clips/<path>`, or None if it isn't an image inside `base`."""
    if not path or "\\" in path or "\x00" in path:
        return None
    try:
        root = base.resolve()
        target = (root / path).resolve()
    except (OSError, ValueError):
        return None
    if not target.is_relative_to(root) or target.suffix.lower() not in IMAGE_TYPES:
        return None
    return target if target.is_file() else None
