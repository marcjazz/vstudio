#!/usr/bin/env python3
"""Local CPU speech-to-speech voice conversion using cached Chatterbox-Turbo-ONNX (q8).

Encodes a driver clip into S3 speech tokens and decodes them with Marco's speaker
identity (primary studio reference + optional weighted multi-clip embedding blend).
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import numpy as np
import onnxruntime
import soundfile as sf
from huggingface_hub import hf_hub_download

MODEL_ID = "ResembleAI/chatterbox-turbo-ONNX"
SAMPLE_RATE = 24000
SILENCE_TOKEN = 4299


def download_model(name: str, dtype: str = "q8") -> str:
    suffix = "" if dtype == "fp32" else "_quantized" if dtype == "q8" else f"_{dtype}"
    filename = f"{name}{suffix}.onnx"
    graph = hf_hub_download(MODEL_ID, subfolder="onnx", filename=filename)
    hf_hub_download(MODEL_ID, subfolder="onnx", filename=f"{filename}_data")
    return graph


def make_session(path: str, threads: int) -> onnxruntime.InferenceSession:
    opts = onnxruntime.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL
    return onnxruntime.InferenceSession(
        path, sess_options=opts, providers=["CPUExecutionProvider"]
    )


def load_mono_24k(path: Path, max_sec: float | None = None) -> np.ndarray:
    wav, sr = sf.read(str(path), dtype="float32")
    if wav.ndim > 1:
        wav = wav.mean(axis=1)
    if sr == 48000:
        wav = wav[::2]
    elif sr != SAMPLE_RATE:
        raise ValueError(f"Expected {SAMPLE_RATE} Hz (or 48000 Hz) WAV, got {sr}: {path}")
    if max_sec is not None:
        max_samples = int(max_sec * SAMPLE_RATE)
        if len(wav) > max_samples:
            wav = wav[:max_samples]
    return np.ascontiguousarray(wav, dtype=np.float32)


def normalize_and_fade(wav: np.ndarray, target_peak: float = 0.84, fade_ms: float = 15.0) -> np.ndarray:
    wav = np.asarray(wav, dtype=np.float32)
    peak = float(np.max(np.abs(wav)))
    if peak > 1e-6:
        wav = wav * (target_peak / peak)
    fade_len = min(int(SAMPLE_RATE * fade_ms / 1000.0), len(wav) // 4)
    if fade_len > 0:
        fade_in = np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
        fade_out = np.linspace(1.0, 0.0, fade_len, dtype=np.float32)
        wav[:fade_len] *= fade_in
        wav[-fade_len:] *= fade_out
    return wav


def parse_drivers(driver_arg: str) -> list[Path]:
    raw = [x.strip() for x in driver_arg.split(",") if x.strip()]
    if len(raw) == 1 and Path(raw[0]).is_dir():
        return sorted(Path(raw[0]).glob("*.wav"))
    return [Path(x) for x in raw]


def main() -> None:
    parser = argparse.ArgumentParser(description="Chatterbox-Turbo-ONNX S2S voice converter")
    parser.add_argument("--ref", required=True, help="Primary 24 kHz mono reference WAV")
    parser.add_argument(
        "--extra-refs",
        default="",
        help="Optional comma-separated extra 24 kHz mono WAVs for speaker embedding blending",
    )
    parser.add_argument(
        "--primary-weight",
        type=float,
        default=0.70,
        help="Total weight for primary + studio refs when blending extra refs (default: 0.70)",
    )
    parser.add_argument(
        "--ref-max-sec",
        type=float,
        default=8.0,
        help="Max seconds to use from primary reference (default: 8.0)",
    )
    parser.add_argument(
        "--driver",
        required=True,
        help="Driver 24 kHz WAV, comma-separated list of WAVs, or directory of WAVs",
    )
    parser.add_argument(
        "--out",
        required=True,
        help="Output WAV path (for single driver) or output directory (for multiple drivers)",
    )
    parser.add_argument(
        "--acoustic-dtype",
        default="q8",
        choices=["q4", "q8", "fp16", "fp32"],
        help="ONNX quantization dtype for speech_encoder and conditional_decoder",
    )
    parser.add_argument("--threads", type=int, default=min(8, os.cpu_count() or 4))
    parser.add_argument("--lead-pad", type=float, default=0.10, help="Leading silence pad (s)")
    parser.add_argument("--trail-pad", type=float, default=0.25, help="Trailing silence pad (s)")
    parser.add_argument("--silence-tokens", type=int, default=5, help="Trailing SILENCE_TOKEN count")
    args = parser.parse_args()

    ref_path = Path(args.ref)
    extra_refs = [Path(x.strip()) for x in args.extra_refs.split(",") if x.strip()]
    drivers = parse_drivers(args.driver)
    if not drivers:
        raise SystemExit("No driver WAV files found.")

    out_path = Path(args.out)
    multi = len(drivers) > 1 or out_path.is_dir() or str(args.out).endswith("/")
    if multi:
        out_path.mkdir(parents=True, exist_ok=True)
    else:
        out_path.parent.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    print(f"Loading {MODEL_ID} ({args.acoustic_dtype}) with threads={args.threads}...")
    enc_path = download_model("speech_encoder", dtype=args.acoustic_dtype)
    dec_path = download_model("conditional_decoder", dtype=args.acoustic_dtype)

    enc_sess = make_session(enc_path, args.threads)

    primary_wav = load_mono_24k(ref_path, max_sec=args.ref_max_sec)
    print(f"Encoding primary reference: {ref_path.name} ({len(primary_wav)/SAMPLE_RATE:.2f}s)")
    _, ref_prompt_token, primary_emb, speaker_features = enc_sess.run(
        None, {"audio_values": primary_wav[np.newaxis, :]}
    )
    primary_norm = float(np.linalg.norm(primary_emb))

    if extra_refs:
        # Weight primary ref + extra Drive refs as studio group (primary_weight),
        # and any non-drive (English) refs as remaining weight (1 - primary_weight).
        drive_embs = [primary_emb]
        other_embs = []
        for er in extra_refs:
            ewav = load_mono_24k(er, max_sec=args.ref_max_sec)
            _, _, emb, _ = enc_sess.run(None, {"audio_values": ewav[np.newaxis, :]})
            print(f"Encoding extra reference: {er.name} ({len(ewav)/SAMPLE_RATE:.2f}s, norm={np.linalg.norm(emb):.3f})")
            if "drive" in er.name.lower():
                drive_embs.append(emb)
            else:
                other_embs.append(emb)
        if other_embs:
            w_drive = args.primary_weight / len(drive_embs)
            w_other = (1.0 - args.primary_weight) / len(other_embs)
            emb_avg = np.zeros_like(primary_emb, dtype=np.float64)
            for e in drive_embs:
                emb_avg += w_drive * e.astype(np.float64)
            for e in other_embs:
                emb_avg += w_other * e.astype(np.float64)
        else:
            emb_avg = np.mean([e.astype(np.float64) for e in drive_embs], axis=0)
        avg_norm = float(np.linalg.norm(emb_avg))
        if avg_norm > 1e-8:
            speaker_embeddings = (emb_avg / avg_norm * primary_norm).astype(np.float32)
        else:
            speaker_embeddings = primary_emb.astype(np.float32)
        cos_sim = float(
            np.dot(primary_emb.flatten(), speaker_embeddings.flatten())
            / (primary_norm * np.linalg.norm(speaker_embeddings) + 1e-8)
        )
        print(
            f"Blended {len(drive_embs)} studio + {len(other_embs)} extra refs "
            f"(primary_weight={args.primary_weight:.2f}, norm={np.linalg.norm(speaker_embeddings):.3f}, cos_to_primary={cos_sim:.4f})"
        )
    else:
        speaker_embeddings = primary_emb.astype(np.float32)

    # Encode all drivers BEFORE loading decoder so peak RAM stays low.
    lead_zeros = np.zeros(int(SAMPLE_RATE * args.lead_pad), dtype=np.float32)
    trail_zeros = np.zeros(int(SAMPLE_RATE * args.trail_pad), dtype=np.float32)
    encoded_drivers: list[tuple[Path, np.ndarray, float]] = []
    for drv_path in drivers:
        drv_wav = load_mono_24k(drv_path)
        dur = len(drv_wav) / SAMPLE_RATE
        padded = np.concatenate([lead_zeros, drv_wav, trail_zeros])
        _, drv_tokens, _, _ = enc_sess.run(None, {"audio_values": padded[np.newaxis, :]})
        print(f"Encoded driver: {drv_path.name} ({dur:.2f}s -> {drv_tokens.shape[1]} tokens)")
        encoded_drivers.append((drv_path, drv_tokens, dur))

    # Free encoder memory before initializing conditional decoder.
    del enc_sess
    dec_sess = make_session(dec_path, args.threads)
    print(f"Decoder ready ({time.time() - t0:.1f}s elapsed). Converting {len(encoded_drivers)} clip(s)...")

    sil_tokens = np.full((1, args.silence_tokens), SILENCE_TOKEN, dtype=np.int64)
    for drv_path, drv_tokens, drv_dur in encoded_drivers:
        td = time.time()
        speech_tokens = np.concatenate([ref_prompt_token, drv_tokens, sil_tokens], axis=1)
        wav = dec_sess.run(
            None,
            {
                "speech_tokens": speech_tokens,
                "speaker_embeddings": speaker_embeddings,
                "speaker_features": speaker_features,
            },
        )[0].squeeze(axis=0)
        wav = normalize_and_fade(wav)
        target = (out_path / drv_path.name) if multi else out_path
        sf.write(str(target), wav, SAMPLE_RATE, subtype="PCM_16")
        print(f"  -> {target} ({len(wav)/SAMPLE_RATE:.2f}s from {drv_dur:.2f}s driver in {time.time() - td:.1f}s)")


if __name__ == "__main__":
    main()
