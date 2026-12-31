"""Content-hash cached narration builder and Whisper pronunciation auditor."""

from __future__ import annotations

import array
import difflib
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Callable

from .config import StudioEnv
from .voices import DEFAULT_MASTER_AF, DEFAULT_PRONUNCIATION_HINTS, resolve_voice_profile

SAMPLE_RATE = 24000
MAX_DRIVER_SEC = 7.8
DUMMY_SUFFIX = " That is all."
VOICE_CONVERT_SCRIPT = Path(__file__).resolve().parent / "_voice_convert.py"

EDGE_HELPER = r"""
import asyncio, sys, edge_tts
voice, text, rate, pitch, out_mp3 = sys.argv[1:6]
async def main():
    last = None
    for attempt in range(1, 5):
        try:
            comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
            await comm.save(out_mp3)
            return
        except Exception as exc:
            last = exc
            print(f"edge-tts retry {attempt}/4: {exc}", file=sys.stderr)
            await asyncio.sleep(1.5 * attempt)
    raise RuntimeError(f"edge-tts failed after 4 attempts: {last}")
asyncio.run(main())
"""


def _probe_duration(ffprobe_bin: str, path: Path) -> float:
    out = subprocess.check_output(
        [ffprobe_bin, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        text=True,
    ).strip()
    return float(out)


def apply_pronunciations(text: str, hints: dict[str, str], use_tech: bool) -> str:
    if not use_tech:
        return text
    out = text
    for term in sorted(hints.keys(), key=len, reverse=True):
        repl = hints[term]
        if not repl or "(" in repl:
            continue
        pattern = re.compile(rf"(?<![\w-]){re.escape(term)}(?![\w-])")
        out = pattern.sub(repl, out)
    return out


def _chunk_hash(spoken: str, rate: str, pitch: str, firm: bool, vc_cfg: dict) -> str:
    payload = {
        "spoken": spoken,
        "rate": rate,
        "pitch": pitch,
        "firm_ending": firm,
        "driver_voice": vc_cfg.get("driver_voice", "en-US-AndrewMultilingualNeural"),
        "primary_ref": vc_cfg.get("primary_ref", ""),
        "extra_refs": vc_cfg.get("extra_refs", []),
        "primary_weight": vc_cfg.get("primary_weight", 0.70),
        "acoustic_dtype": vc_cfg.get("acoustic_dtype", "q8"),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _load_pcm16(path: Path) -> tuple[array.array, int]:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        data = array.array("h")
        data.frombytes(wf.readframes(wf.getnframes()))
    return data, sr


def _write_pcm16(path: Path, samples: array.array, sr: int) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())


def _trim_outer_silence(
    samples: array.array,
    sr: int,
    thresh: float = 0.012,
    lead_s: float = 0.04,
    tail_s: float = 0.08,
    fade_ms: float = 15.0,
) -> array.array:
    frame = sr // 100
    n = len(samples) // frame
    if n == 0:
        return samples
    active = [
        k
        for k in range(n)
        if math.sqrt(sum(x * x for x in samples[k * frame : (k + 1) * frame]) / frame) / 32768.0 > thresh
    ]
    if not active:
        return samples
    s_idx = max(0, int((active[0] / 100.0 - lead_s) * sr))
    e_idx = min(len(samples), int(((active[-1] + 1) / 100.0 + tail_s) * sr))
    out = array.array("h", samples[s_idx:e_idx])
    f = min(int(sr * fade_ms / 1000.0), len(out) // 4)
    for j in range(f):
        out[j] = int(out[j] * (j / max(1, f)))
        out[-f + j] = int(out[-f + j] * (1.0 - (j + 1) / max(1, f)))
    return out


def _trim_trailing_dummy(wav_path: Path) -> str:
    samples, sr = _load_pcm16(wav_path)
    frame = sr // 100
    n = len(samples) // frame
    rms = [math.sqrt(sum(x * x for x in samples[k * frame : (k + 1) * frame]) / frame) / 32768.0 for k in range(n)]
    start_f = int(n * 0.55)
    best_len = 0
    best_range = None
    cur_start = None
    for i in range(start_f, n):
        if rms[i] < 0.008 and cur_start is None:
            cur_start = i
        elif rms[i] >= 0.008 and cur_start is not None:
            if i - cur_start > best_len:
                best_len = i - cur_start
                best_range = (cur_start, i)
            cur_start = None
    if cur_start is not None and (n - cur_start) > best_len and cur_start < n - 30:
        best_range = (cur_start, n)
    if best_range is None or best_len < 12:
        raise RuntimeError(f"firm_ending trim failed: no silence valley >=120ms in {wav_path.name}")
    s_f, e_f = best_range
    cut_sample = min(len(samples), int((s_f / 100.0 + 0.14) * sr))
    out = array.array("h", samples[:cut_sample])
    f = min(int(0.015 * sr), len(out) // 4)
    for j in range(f):
        out[-f + j] = int(out[-f + j] * (1.0 - (j + 1) / max(1, f)))
    _write_pcm16(wav_path, out, sr)
    return f"trimmed at {cut_sample/sr:.3f}s (valley {s_f/100:.2f}-{e_f/100:.2f}s)"


def _load_script_and_profile(env: StudioEnv, proj: Path, voice_override: str | None) -> tuple[dict, dict, Path | None]:
    script_path = proj / "script.json"
    if not script_path.is_file():
        raise FileNotFoundError(f"script.json not found in {proj}")
    script = json.loads(script_path.read_text(encoding="utf-8"))

    voice_ref = voice_override or script.get("voice_profile") or ""
    profile_path = None
    if voice_ref:
        try:
            profile_path = resolve_voice_profile(env, voice_ref)
        except FileNotFoundError:
            profile_path = None

    if profile_path and profile_path.is_file():
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
    else:
        profile = {
            "owner": "default-tts",
            "voice_conversion": {
                "profile_id": "edge-tts-direct",
                "driver_engine": "edge-tts",
                "driver_voice": "en-US-AndrewMultilingualNeural",
                "primary_ref": "",
                "extra_refs": [],
                "primary_weight": 0.70,
                "acoustic_dtype": "q8",
                "max_chunk_sec": MAX_DRIVER_SEC,
                "mastering_af": DEFAULT_MASTER_AF,
            },
            "pronunciation_hints": dict(DEFAULT_PRONUNCIATION_HINTS),
        }
    return script, profile, profile_path


def build_voiceover_plan(
    env: StudioEnv,
    project_dir: str,
    voice: str | None = None,
    only_chunks: list[str] | None = None,
    force: bool = False,
    no_convert: bool = False,
) -> dict:
    proj = Path(project_dir).expanduser().resolve()
    script, profile, profile_path = _load_script_and_profile(env, proj, voice)
    vc = profile["voice_conversion"]
    hints = profile.get("pronunciation_hints", DEFAULT_PRONUNCIATION_HINTS)
    use_tech = bool(script.get("apply_tech_pronunciations", False))
    convert_active = (not no_convert) and (profile_path is not None) and bool(vc.get("primary_ref"))

    only_set = set(only_chunks or [])
    cache_dir = proj / "assets" / "audio" / ".vo-cache"
    drv_cache = cache_dir / "drivers"
    conv_cache = cache_dir / "converted"

    chunks = []
    for act in script["acts"]:
        for ch in act["chunks"]:
            cid = ch["id"]
            raw_text = ch["text"].strip()
            spoken = ch.get("spoken") or apply_pronunciations(raw_text, hints, use_tech)
            rate = ch.get("rate", "+0%")
            pitch = ch.get("pitch", "-1Hz")
            pause_after = float(ch.get("pause_after", 0.25))
            firm = bool(ch.get("firm_ending", False))
            h = _chunk_hash(spoken, rate, pitch, firm, vc)
            drv_wav = drv_cache / f"{cid}.{h}.wav"
            conv_wav = conv_cache / f"{cid}.{h}.wav"
            need_build = force or (cid in only_set) or not (drv_wav.is_file() and ((not convert_active) or conv_wav.is_file()))
            chunks.append(
                {
                    "id": cid,
                    "act": act["id"],
                    "act_title": act.get("title", act["id"]),
                    "scene_id": act.get("scene_id", act["id"]),
                    "text": raw_text,
                    "spoken": spoken,
                    "rate": rate,
                    "pitch": pitch,
                    "pause_after": pause_after,
                    "firm_ending": firm,
                    "hash": h,
                    "drv_wav": str(drv_wav),
                    "conv_wav": str(conv_wav),
                    "need_build": need_build,
                }
            )

    hits = sum(1 for c in chunks if not c["need_build"])
    return {
        "project": str(proj),
        "preset": script.get("preset"),
        "profile_id": vc.get("profile_id"),
        "profile_path": str(profile_path) if profile_path else None,
        "voice_conversion_enabled": convert_active,
        "apply_tech_pronunciations": use_tech,
        "total_chunks": len(chunks),
        "cached_chunks": hits,
        "to_build": len(chunks) - hits,
        "chunks": [
            {
                "id": c["id"],
                "act": c["act"],
                "status": "build" if c["need_build"] else "cache",
                "firm_ending": c["firm_ending"],
                "spoken": c["spoken"],
            }
            for c in chunks
        ],
        "_internal": {
            "chunks": chunks,
            "vc": vc,
            "profile_path": str(profile_path) if profile_path else None,
            "convert_active": convert_active,
        },
    }


def run_build_voiceover(
    env: StudioEnv,
    project_dir: str,
    log: Callable[[str], None],
    voice: str | None = None,
    only_chunks: list[str] | None = None,
    force: bool = False,
    no_convert: bool = False,
) -> dict:
    if not env.ffmpeg_bin or not env.ffprobe_bin:
        raise RuntimeError("FFmpeg and FFprobe are required for build_voiceover.")
    if not env.edge_python:
        raise RuntimeError("edge-tts Python environment not found (install edge-tts or set STUDIO_EDGE_PYTHON).")

    plan = build_voiceover_plan(env, project_dir, voice=voice, only_chunks=only_chunks, force=force, no_convert=no_convert)
    internal = plan.pop("_internal")
    chunks = internal["chunks"]
    vc = internal["vc"]
    convert_active = internal["convert_active"]
    profile_path = Path(internal["profile_path"]) if internal["profile_path"] else None

    if convert_active and not env.voice_python:
        raise RuntimeError("ONNX voice conversion requested but STUDIO_VOICE_PYTHON was not found (pass no_convert=true to use direct edge-tts).")

    proj = Path(project_dir).expanduser().resolve()
    drv_cache = proj / "assets" / "audio" / ".vo-cache" / "drivers"
    conv_cache = proj / "assets" / "audio" / ".vo-cache" / "converted"
    acts_dir = proj / "assets" / "audio" / "acts"
    final_vo = proj / "assets" / "audio" / "vo.wav"
    timings_out = proj / "assets" / "audio" / "timings.json"
    drv_cache.mkdir(parents=True, exist_ok=True)
    conv_cache.mkdir(parents=True, exist_ok=True)
    acts_dir.mkdir(parents=True, exist_ok=True)

    max_sec = float(vc.get("max_chunk_sec", MAX_DRIVER_SEC))
    dirty: list[tuple[dict, Path]] = []
    for c in chunks:
        if not c["need_build"]:
            continue
        drv_path = Path(c["drv_wav"])
        spoken_tts = f"{c['spoken']}{DUMMY_SUFFIX}" if c["firm_ending"] else c["spoken"]
        log(f"Synthesizing driver {c['id']} (firm={c['firm_ending']})")
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
            tmp_mp3 = Path(tf.name)
        try:
            subprocess.run(
                [env.edge_python, "-c", EDGE_HELPER, vc["driver_voice"], spoken_tts, c["rate"], c["pitch"], str(tmp_mp3)],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [
                    env.ffmpeg_bin, "-y", "-i", str(tmp_mp3),
                    "-af", "silenceremove=start_periods=1:start_threshold=-42dB:start_silence=0.03,areverse,silenceremove=start_periods=1:start_threshold=-42dB:start_silence=0.05,areverse",
                    "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le",
                    str(drv_path), "-loglevel", "error",
                ],
                check=True,
            )
        finally:
            tmp_mp3.unlink(missing_ok=True)
        if c["firm_ending"]:
            info = _trim_trailing_dummy(drv_path)
            log(f"  {c['id']} {info}")
        dur = _probe_duration(env.ffprobe_bin, drv_path)
        if dur > max_sec:
            raise RuntimeError(f"Chunk {c['id']} is {dur:.2f}s (> {max_sec:.1f}s limit). Split it into two chunks.")
        dirty.append((c, drv_path))

    if dirty and convert_active and profile_path:
        prof_dir = profile_path.parent
        primary_ref = prof_dir / vc["primary_ref"]
        extra_refs = [prof_dir / r for r in vc.get("extra_refs", [])]
        log(f"Running offline S2S voice conversion on {len(dirty)} chunk(s)")
        with tempfile.TemporaryDirectory(prefix="vsmcp_conv_") as tmpdir:
            tmp_out = Path(tmpdir)
            env_vars = os.environ.copy()
            env_vars["HF_HUB_OFFLINE"] = "1"
            cmd = [
                env.voice_python,
                str(VOICE_CONVERT_SCRIPT),
                "--ref", str(primary_ref),
                "--extra-refs", ",".join(str(p) for p in extra_refs),
                "--primary-weight", str(vc.get("primary_weight", 0.70)),
                "--acoustic-dtype", str(vc.get("acoustic_dtype", "q8")),
                "--driver", ",".join(str(d) for _, d in dirty),
                "--out", str(tmp_out),
            ]
            subprocess.run(cmd, check=True, env=env_vars)
            for c, drv_path in dirty:
                produced = tmp_out / drv_path.name
                if not produced.is_file():
                    raise RuntimeError(f"Missing converted output: {produced}")
                Path(c["conv_wav"]).write_bytes(produced.read_bytes())

    master_af = vc.get("mastering_af", DEFAULT_MASTER_AF)
    full_samples = array.array("h")
    act_samples: dict[str, array.array] = {}
    timings = []
    cursor = 0.0

    for c in chunks:
        src = Path(c["conv_wav"]) if convert_active else Path(c["drv_wav"])
        raw, sr = _load_pcm16(src)
        trimmed = _trim_outer_silence(raw, sr)
        dur = len(trimmed) / sr
        pause = c["pause_after"]
        timings.append(
            {
                "id": c["id"],
                "act": c["act"],
                "act_title": c["act_title"],
                "scene_id": c["scene_id"],
                "text": c["text"],
                "spoken": c["spoken"],
                "firm_ending": c["firm_ending"],
                "start": round(cursor, 4),
                "end": round(cursor + dur, 4),
                "duration": round(dur, 4),
                "pause_after": round(pause, 4),
            }
        )
        full_samples.extend(trimmed)
        act_buf = act_samples.setdefault(c["act"], array.array("h"))
        act_buf.extend(trimmed)
        if pause > 0:
            full_samples.extend(array.array("h", [0]) * int(round(pause * sr)))
            act_pause = pause if pause < 0.65 else 0.25
            act_buf.extend(array.array("h", [0]) * int(round(act_pause * sr)))
        cursor += dur + pause

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as rf:
        raw_full = Path(rf.name)
    try:
        _write_pcm16(raw_full, full_samples, SAMPLE_RATE)
        subprocess.run(
            [env.ffmpeg_bin, "-y", "-i", str(raw_full), "-af", master_af, "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(final_vo), "-loglevel", "error"],
            check=True,
        )
    finally:
        raw_full.unlink(missing_ok=True)

    for act_id, buf in act_samples.items():
        act_out = acts_dir / f"{act_id}.wav"
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as af:
            act_raw = Path(af.name)
        try:
            _write_pcm16(act_raw, buf, SAMPLE_RATE)
            subprocess.run(
                [env.ffmpeg_bin, "-y", "-i", str(act_raw), "-af", master_af, "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(act_out), "-loglevel", "error"],
                check=True,
            )
        finally:
            act_raw.unlink(missing_ok=True)

    timings_out.write_text(json.dumps(timings, indent=2) + "\n", encoding="utf-8")
    final_dur = _probe_duration(env.ffprobe_bin, final_vo)
    vol_out = subprocess.check_output(
        [env.ffmpeg_bin, "-i", str(final_vo), "-af", "volumedetect", "-f", "null", "-"],
        stderr=subprocess.STDOUT,
        text=True,
    )
    vol_stats = [ln.strip() for ln in vol_out.splitlines() if "mean_volume" in ln or "max_volume" in ln]
    log(f"Mastered VO complete ({final_dur:.2f}s)")
    return {
        "vo_path": str(final_vo),
        "timings_path": str(timings_out),
        "duration_sec": round(final_dur, 3),
        "volume": vol_stats,
        "built_chunks": len(dirty),
        "cached_chunks": plan["cached_chunks"],
        "voice_conversion_enabled": convert_active,
    }


def _norm_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def audit_voiceover(
    env: StudioEnv,
    project_dir: str,
    log: Callable[[str], None] | None = None,
    whisper_model: str = "tiny.en",
    language: str = "en",
) -> dict:
    """Run Whisper ASR per act and diff normalized words against script.json."""
    if not env.whisper_bin:
        raise RuntimeError("Whisper CLI not found (install openai-whisper or set STUDIO_WHISPER_BIN).")
    proj = Path(project_dir).expanduser().resolve()
    script = json.loads((proj / "script.json").read_text(encoding="utf-8"))
    acts_dir = proj / "assets" / "audio" / "acts"

    reports = []
    with tempfile.TemporaryDirectory(prefix="vsmcp_audit_") as tmpdir:
        tmp = Path(tmpdir)
        for act in script["acts"]:
            aid = act["id"]
            wav = acts_dir / f"{aid}.wav"
            if not wav.is_file():
                continue
            if log:
                log(f"Auditing {aid} with Whisper ({whisper_model})")
            subprocess.run(
                [
                    env.whisper_bin, str(wav),
                    "--model", whisper_model,
                    "--language", language,
                    "--output_format", "json",
                    "--output_dir", str(tmp),
                    "--verbose", "False",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            transcript = json.loads((tmp / f"{aid}.json").read_text(encoding="utf-8")).get("text", "").strip()
            expected_text = " ".join(c["text"].strip() for c in act["chunks"])
            exp_tok = _norm_tokens(expected_text)
            got_tok = _norm_tokens(transcript)
            sm = difflib.SequenceMatcher(a=exp_tok, b=got_tok)
            mismatches = []
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag != "equal":
                    mismatches.append(
                        {
                            "kind": tag,
                            "expected": " ".join(exp_tok[i1:i2]),
                            "heard": " ".join(got_tok[j1:j2]),
                        }
                    )
            reports.append(
                {
                    "act": aid,
                    "wav": str(wav),
                    "match_ratio": round(sm.ratio(), 3),
                    "expected": expected_text,
                    "heard": transcript,
                    "mismatches": mismatches,
                }
            )

    return {
        "project": str(proj),
        "acts_audited": len(reports),
        "overall_match_ratio": round(sum(r["match_ratio"] for r in reports) / max(1, len(reports)), 3),
        "acts": reports,
    }
