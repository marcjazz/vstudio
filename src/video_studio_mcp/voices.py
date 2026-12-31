"""Voice onboarding and registry stored under STUDIO_HOME/voices/ (outside Git)."""

from __future__ import annotations

import array
import json
import math
import re
import subprocess
import wave
from datetime import datetime, timezone
from pathlib import Path

from .config import StudioEnv

SAMPLE_RATE = 24000
DEFAULT_PRONUNCIATION_HINTS = {
    "rustc": "Rust compiler",
    "SHA-256": "SHA two fifty six",
    "crates.io": "crates dot I O",
    "typestate": "type-state",
    "OIDC": "O I D C",
    "SD-JWT": "S D J W T",
    "SAML": "Sammel",
    "SSO": "ess-ess-oh",
    "CSRF": "C-S-R-F",
    "Auth.js": "Auth dot J S",
    "Axum": "Ack-sum",
    "Cargo": "car-go",
    "unwired": "un-wired",
}
DEFAULT_MASTER_AF = (
    "highpass=f=80,"
    "equalizer=f=150:t=q:w=1.2:g=1.5,"
    "equalizer=f=3800:t=q:w=1.5:g=2.4,"
    "equalizer=f=7500:t=q:w=1.2:g=1.0,"
    "acompressor=threshold=-19dB:ratio=3:attack=8:release=110,"
    "loudnorm=I=-16:TP=-1.5:LRA=11"
)


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise ValueError(f"Invalid voice name: {name!r}")
    return slug


def _clean_to_24k(ffmpeg_bin: str, src: Path, dst: Path) -> None:
    """Denoise, high-pass, and loudness-normalize raw audio to 24 kHz mono PCM16."""
    primary_af = "highpass=f=80,afftdn=nf=-25,loudnorm=I=-18:TP=-1.5:LRA=11"
    fallback_af = "highpass=f=80,loudnorm=I=-18:TP=-1.5:LRA=11"
    for af in (primary_af, fallback_af):
        res = subprocess.run(
            [
                ffmpeg_bin, "-y", "-i", str(src),
                "-af", af,
                "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le",
                str(dst), "-loglevel", "error",
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            return
    raise RuntimeError(f"FFmpeg failed while cleaning {src}: {res.stderr.strip()}")


def _extract_best_window(wav_path: Path, target_sec: float = 8.0) -> dict:
    """Pick the cleanest speech-dense 8.0 s segment using stdlib 100 ms RMS windows."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        n = wf.getnframes()
        samples = array.array("h")
        samples.frombytes(wf.readframes(n))

    total_sec = len(samples) / sr
    if total_sec <= 0.2:
        raise ValueError(f"Audio clip too short ({total_sec:.2f}s): {wav_path}")

    win_n = int(sr * 0.1)  # 100 ms
    n_wins = len(samples) // win_n
    rms = []
    for k in range(n_wins):
        seg = samples[k * win_n : (k + 1) * win_n]
        rms.append(math.sqrt(sum(x * x for x in seg) / win_n) / 32768.0)

    target_wins = int(round(target_sec / 0.1))
    if n_wins <= target_wins:
        s_idx, e_idx = 0, len(samples)
        score = sum(rms) / max(1, len(rms))
    else:
        best_score = -1.0
        best_start = 0
        for i in range(0, n_wins - target_wins + 1):
            window = rms[i : i + target_wins]
            # Reward active speech density (> 0.015 RMS) while avoiding clipped extremes
            active_ratio = sum(1 for v in window if 0.015 < v < 0.70) / target_wins
            mean_rms = sum(window) / target_wins
            score = active_ratio * 2.0 + mean_rms
            if score > best_score:
                best_score = score
                best_start = i
        s_idx = best_start * win_n
        e_idx = s_idx + target_wins * win_n
        score = best_score

    out = array.array("h", samples[s_idx:e_idx])
    fade = min(int(0.015 * sr), len(out) // 4)
    for j in range(fade):
        out[j] = int(out[j] * (j / max(1, fade)))
        out[-fade + j] = int(out[-fade + j] * (1.0 - (j + 1) / max(1, fade)))

    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(out.tobytes())

    mean_sq = sum(x * x for x in out) / max(1, len(out))
    rms_db = 20.0 * math.log10(max(1e-6, math.sqrt(mean_sq) / 32768.0))
    return {
        "source_duration_sec": round(total_sec, 2),
        "selected_start_sec": round(s_idx / sr, 2),
        "selected_duration_sec": round(len(out) / sr, 2),
        "rms_db": round(rms_db, 1),
        "density_score": round(score, 3),
    }


def list_voices(env: StudioEnv) -> list[dict]:
    env.ensure_dirs()
    out = []
    for p in sorted(env.voices_dir.glob("*/profile.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            vc = data.get("voice_conversion", {})
            out.append(
                {
                    "id": p.parent.name,
                    "owner": data.get("owner", p.parent.name),
                    "profile_path": str(p),
                    "driver_voice": vc.get("driver_voice"),
                    "primary_ref": vc.get("primary_ref"),
                    "extra_refs": vc.get("extra_refs", []),
                    "updated": data.get("updated"),
                }
            )
        except Exception:
            continue
    return out


def resolve_voice_profile(env: StudioEnv, voice: str | None) -> Path | None:
    if not voice:
        return None
    cand = Path(voice).expanduser()
    if cand.is_file():
        return cand.resolve()
    by_name = env.voices_dir / _slugify(voice) / "profile.json"
    if by_name.is_file():
        return by_name.resolve()
    raise FileNotFoundError(f"Voice profile not found: {voice} (checked file path and {env.voices_dir})")


def register_voice(
    env: StudioEnv,
    name: str,
    audio_path: str,
    extra_audio_path: str | None = None,
    primary_weight: float = 0.70,
    driver_voice: str = "en-US-AndrewMultilingualNeural",
) -> dict:
    if not env.ffmpeg_bin:
        raise RuntimeError("FFmpeg is required for register_voice (install ffmpeg or set STUDIO_FFMPEG_BIN).")
    env.ensure_dirs()
    src = Path(audio_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Audio file not found: {src}")

    slug = _slugify(name)
    vdir = env.voices_dir / slug
    vdir.mkdir(parents=True, exist_ok=True)

    primary_wav = vdir / "ref-primary.wav"
    _clean_to_24k(env.ffmpeg_bin, src, primary_wav)
    primary_stats = _extract_best_window(primary_wav, target_sec=8.0)

    extra_refs: list[str] = []
    extra_stats = None
    if extra_audio_path:
        extra_src = Path(extra_audio_path).expanduser().resolve()
        if not extra_src.is_file():
            raise FileNotFoundError(f"Extra audio file not found: {extra_src}")
        sec_wav = vdir / "ref-secondary.wav"
        _clean_to_24k(env.ffmpeg_bin, extra_src, sec_wav)
        extra_stats = _extract_best_window(sec_wav, target_sec=8.0)
        extra_refs.append(sec_wav.name)

    today = datetime.now(timezone.utc).date().isoformat()
    profile = {
        "owner": name,
        "id": slug,
        "updated": today,
        "preferred_profile": f"{slug}-v2-vc",
        "voice_conversion": {
            "profile_id": f"{slug}-v2-vc",
            "driver_engine": "edge-tts",
            "driver_voice": driver_voice,
            "primary_ref": primary_wav.name,
            "extra_refs": extra_refs,
            "primary_weight": primary_weight,
            "acoustic_dtype": "q8",
            "max_chunk_sec": 7.8,
            "mastering_af": DEFAULT_MASTER_AF,
        },
        "pronunciation_hints": dict(DEFAULT_PRONUNCIATION_HINTS),
        "source_note": f"Registered from {src.name} via video-studio-mcp register_voice.",
    }
    profile_path = vdir / "profile.json"
    profile_path.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")

    return {
        "id": slug,
        "owner": name,
        "profile_path": str(profile_path),
        "primary_ref": str(primary_wav),
        "primary_stats": primary_stats,
        "extra_refs": [str(vdir / r) for r in extra_refs],
        "extra_stats": extra_stats,
        "driver_voice": driver_voice,
    }
