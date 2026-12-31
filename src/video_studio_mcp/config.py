"""Portable environment discovery and STUDIO_HOME directory layout.

Zero hardcoded machine paths are required: binaries are discovered from explicit
env vars first, then PATH, then common user tool locations (~/.local/bin, nvm, uv).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = PACKAGE_DIR.parent.parent
BUILTIN_PRESETS_DIR = (
    PACKAGE_DIR / "presets"
    if (PACKAGE_DIR / "presets").is_dir()
    else PACKAGE_ROOT / "presets"
)


def _find_binary(env_var: str, names: list[str], extra_candidates: list[Path] | None = None) -> str | None:
    override = os.environ.get(env_var, "").strip()
    if override:
        p = Path(override).expanduser()
        if p.is_file():
            return str(p)
        resolved = shutil.which(override)
        if resolved:
            return resolved
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for cand in extra_candidates or []:
        if cand.is_file():
            return str(cand)
    return None


def _python_has_module(python_bin: str, module: str) -> bool:
    try:
        res = subprocess.run(
            [python_bin, "-c", f"import {module}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return res.returncode == 0
    except Exception:
        return False


def _find_python_with_module(env_var: str, module: str, extra_candidates: list[Path]) -> str | None:
    override = os.environ.get(env_var, "").strip()
    if override:
        p = Path(override).expanduser()
        if p.is_file() and _python_has_module(str(p), module):
            return str(p)
    if _python_has_module(sys.executable, module):
        return sys.executable
    for cand in extra_candidates:
        if cand.is_file() and _python_has_module(str(cand), module):
            return str(cand)
    return None


@dataclass(frozen=True)
class StudioEnv:
    studio_home: Path
    presets_dir: Path
    voices_dir: Path
    projects_dir: Path
    jobs_dir: Path
    secrets_dir: Path
    ffmpeg_bin: str | None
    ffprobe_bin: str | None
    whisper_bin: str | None
    hyperframes_bin: str | None
    edge_python: str | None
    voice_python: str | None

    def ensure_dirs(self) -> None:
        for d in (
            self.studio_home,
            self.presets_dir,
            self.voices_dir,
            self.projects_dir,
            self.jobs_dir,
            self.secrets_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


def discover_env() -> StudioEnv:
    home = Path.home()
    studio_home = Path(os.environ.get("STUDIO_HOME", str(home / ".video-studio"))).expanduser().resolve()

    nvm_hf = sorted((home / ".nvm" / "versions" / "node").glob("*/bin/hyperframes"), reverse=True)
    local_bin = home / ".local" / "bin"

    ffmpeg_bin = _find_binary("STUDIO_FFMPEG_BIN", ["ffmpeg"], [local_bin / "ffmpeg"])
    ffprobe_bin = _find_binary("STUDIO_FFPROBE_BIN", ["ffprobe"], [local_bin / "ffprobe"])
    whisper_bin = _find_binary("STUDIO_WHISPER_BIN", ["whisper"], [local_bin / "whisper"])
    hyperframes_bin = _find_binary("STUDIO_HYPERFRAMES_BIN", ["hyperframes"], nvm_hf)

    edge_candidates = [
        home / ".local" / "share" / "uv" / "tools" / "edge-tts" / "bin" / "python",
        studio_home / ".venv" / "bin" / "python",
    ]
    voice_candidates = [
        studio_home / ".venv-voice" / "bin" / "python",
        studio_home / ".venv" / "bin" / "python",
        PACKAGE_ROOT / ".venv-voice" / "bin" / "python",
    ]

    edge_python = _find_python_with_module("STUDIO_EDGE_PYTHON", "edge_tts", edge_candidates)
    voice_python = _find_python_with_module("STUDIO_VOICE_PYTHON", "onnxruntime", voice_candidates)

    return StudioEnv(
        studio_home=studio_home,
        presets_dir=studio_home / "presets",
        voices_dir=studio_home / "voices",
        projects_dir=studio_home / "projects",
        jobs_dir=studio_home / "jobs",
        secrets_dir=studio_home / "secrets",
        ffmpeg_bin=ffmpeg_bin,
        ffprobe_bin=ffprobe_bin,
        whisper_bin=whisper_bin,
        hyperframes_bin=hyperframes_bin,
        edge_python=edge_python,
        voice_python=voice_python,
    )


def check_environment() -> dict:
    env = discover_env()
    env.ensure_dirs()
    checks = {
        "python": {"ok": True, "path": sys.executable, "version": sys.version.split()[0]},
        "ffmpeg": {
            "ok": env.ffmpeg_bin is not None,
            "path": env.ffmpeg_bin,
            "hint": None if env.ffmpeg_bin else "Install FFmpeg and add to PATH (or set STUDIO_FFMPEG_BIN).",
        },
        "ffprobe": {
            "ok": env.ffprobe_bin is not None,
            "path": env.ffprobe_bin,
            "hint": None if env.ffprobe_bin else "Install FFprobe alongside FFmpeg (or set STUDIO_FFPROBE_BIN).",
        },
        "hyperframes": {
            "ok": env.hyperframes_bin is not None,
            "path": env.hyperframes_bin,
            "hint": None if env.hyperframes_bin else "Install HyperFrames CLI: npm i -g hyperframes (or set STUDIO_HYPERFRAMES_BIN).",
        },
        "edge_tts": {
            "ok": env.edge_python is not None,
            "path": env.edge_python,
            "hint": None if env.edge_python else "Install edge-tts: uv tool install edge-tts (or set STUDIO_EDGE_PYTHON).",
        },
        "voice_conversion_onnx": {
            "ok": env.voice_python is not None,
            "path": env.voice_python,
            "optional": True,
            "hint": None if env.voice_python else "Optional for local voice cloning: install video-studio-mcp[voice] and set STUDIO_VOICE_PYTHON.",
        },
        "whisper": {
            "ok": env.whisper_bin is not None,
            "path": env.whisper_bin,
            "optional": True,
            "hint": None if env.whisper_bin else "Optional for word-level sync & VO audit: uv tool install openai-whisper.",
        },
    }
    required_ok = all(checks[k]["ok"] for k in ("python", "ffmpeg", "ffprobe", "hyperframes"))
    return {
        "ok": required_ok,
        "studio_home": str(env.studio_home),
        "builtin_presets_dir": str(BUILTIN_PRESETS_DIR),
        "checks": checks,
    }
