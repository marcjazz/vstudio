"""Preset, project scaffolding, sync, QA, preview, render, and publish operations."""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .config import BUILTIN_PRESETS_DIR, StudioEnv
from .voices import resolve_voice_profile

HYPERFRAMES_VERSION = "0.10.82"


def _fmt_ts(sec: float) -> str:
    total = max(0, int(round(sec)))
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _probe_duration(ffprobe_bin: str | None, path: Path) -> float | None:
    if not ffprobe_bin or not path.is_file():
        return None
    out = subprocess.check_output(
        [ffprobe_bin, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        text=True,
    ).strip()
    return float(out)


def list_presets(env: StudioEnv) -> list[dict]:
    env.ensure_dirs()
    merged: dict[str, dict] = {}
    for source, directory in (("builtin", BUILTIN_PRESETS_DIR), ("user", env.presets_dir)):
        if not directory.is_dir():
            continue
        for p in sorted(directory.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                pid = data.get("id", p.stem)
                merged[pid] = {
                    "id": pid,
                    "name": data.get("name", pid),
                    "category": data.get("category", "custom"),
                    "source": source,
                    "path": str(p),
                    "apply_tech_pronunciations": bool(data.get("apply_tech_pronunciations", False)),
                }
            except Exception:
                continue
    return list(merged.values())


def load_preset(env: StudioEnv, name: str) -> dict:
    cand = Path(name).expanduser()
    if cand.is_file():
        return json.loads(cand.read_text(encoding="utf-8"))
    for directory in (env.presets_dir, BUILTIN_PRESETS_DIR):
        p = directory / f"{name}.json"
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    avail = ", ".join(x["id"] for x in list_presets(env))
    raise FileNotFoundError(f"Preset not found: {name} (available: {avail})")


def create_preset(
    env: StudioEnv,
    preset_id: str,
    name: str,
    category: str = "general-non-coding",
    accent_focal: str = "#f59e0b",
    accent_text: str = "#fbbf24",
    display_font: str = "Playfair Display",
    body_font: str = "Inter",
    mono_font: str = "Space Mono",
    wordmark: str = "",
    cta_command: str = "See links in description",
    site_url: str = "Link in description",
    apply_tech_pronunciations: bool = False,
    claim_guardrails: list[str] | None = None,
) -> dict:
    env.ensure_dirs()
    slug = re.sub(r"[^a-z0-9-]+", "-", preset_id.lower()).strip("-")
    if not slug:
        raise ValueError(f"Invalid preset_id: {preset_id!r}")
    data = {
        "id": slug,
        "name": name,
        "category": category,
        "archetype": "Custom Channel Preset",
        "apply_tech_pronunciations": bool(apply_tech_pronunciations),
        "palette": {
            "bg": "#0c0c0e",
            "card": "#18181b",
            "border": "#27272a",
            "input": "#3f3f46",
            "fg": "#fafafa",
            "muted": "#a1a1aa",
            "accent_text": accent_text,
            "accent_focal": accent_focal,
            "logo_mark": accent_focal,
            "cta_fill": accent_focal,
            "success": "#34d399",
            "danger": "#fb7185",
            "info": "#60a5fa",
            "warning": "#facc15",
        },
        "fonts": {
            "display": display_font,
            "body": body_font,
            "mono": mono_font,
            "min_px_1080p": 29,
        },
        "brand": {
            "wordmark": wordmark or name,
            "logo_svg_rel": None,
            "logo_crossbar_only_color": None,
            "cta_prefix": "",
            "cta_command": cta_command,
            "site_url": site_url,
            "meta_suffix": name,
            "default_bgm_volume": 0.14,
        },
        "safe_area": {"left_px": 160, "width_px": 1600, "top_px": 56, "bottom_px": 980},
        "banned_defaults": [
            "Bullet slides, icons-in-circles, 3 vertical cards in a row",
            "Glows, drop shadows, glassmorphism",
            "Static stretches > 3.0 s without intentional data-hold (final end card only)",
        ],
        "claim_guardrails": claim_guardrails or ["Verify facts, dates, and source attributions before narration."],
    }
    out = env.presets_dir / f"{slug}.json"
    out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"id": slug, "name": name, "path": str(out), "preset": data}


def create_project(
    env: StudioEnv,
    slug: str,
    title: str,
    preset_name: str = "editorial-general",
    fmt: str = "16:9",
    out_dir: str | None = None,
    voice: str | None = None,
    bgm_path: str | None = None,
) -> dict:
    if fmt not in ("16:9", "9:16"):
        raise ValueError("format must be '16:9' or '9:16'")
    env.ensure_dirs()
    preset = load_preset(env, preset_name)
    safe_slug = re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-")
    if not safe_slug:
        raise ValueError(f"Invalid slug: {slug!r}")
    parent = Path(out_dir).expanduser().resolve() if out_dir else env.projects_dir
    proj = parent / safe_slug
    if proj.exists():
        raise FileExistsError(f"Project directory already exists: {proj}")

    for sub in ("compositions", "assets/audio", "assets/bgm", "assets/sfx", "assets/logo"):
        (proj / sub).mkdir(parents=True, exist_ok=True)

    voice_profile_path = str(resolve_voice_profile(env, voice)) if voice else ""

    has_bgm = False
    if bgm_path:
        src_bgm = Path(bgm_path).expanduser().resolve()
        if not src_bgm.is_file():
            raise FileNotFoundError(f"BGM file not found: {src_bgm}")
        shutil.copy2(src_bgm, proj / "assets/bgm/track.mp3")
        has_bgm = True

    p = preset["palette"]
    f = preset["fonts"]
    b = preset["brand"]
    w, h = (1920, 1080) if fmt == "16:9" else (1080, 1920)
    left, cw = (160, 1600) if fmt == "16:9" else (80, 860)
    headline_size = 76 if fmt == "16:9" else 68
    wm_size = 84 if fmt == "16:9" else 68
    esc_title = html.escape(title)
    esc_wm = html.escape(b["wordmark"])
    esc_cta = html.escape(b["cta_command"])
    esc_url = html.escape(b["site_url"])
    prefix_html = f'<span class="s2-prompt">{html.escape(b["cta_prefix"])}</span>' if b.get("cta_prefix") else ""

    (proj / "hyperframes.json").write_text(
        json.dumps(
            {
                "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
                "registry": "https://raw.githubusercontent.com/heygen-com/hyperframes/main/registry",
                "paths": {"blocks": "compositions", "components": "compositions/components", "assets": "assets"},
                "media": {"autoProxy": True},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (proj / "package.json").write_text(
        json.dumps(
            {
                "name": f"video-{safe_slug}",
                "private": True,
                "type": "module",
                "scripts": {
                    "dev": f"npx --yes hyperframes@{HYPERFRAMES_VERSION} preview",
                    "check": f"npx --yes hyperframes@{HYPERFRAMES_VERSION} check",
                    "render": f"npx --yes hyperframes@{HYPERFRAMES_VERSION} render",
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    meta = {
        "id": safe_slug,
        "title": title,
        "preset": preset["id"],
        "format": fmt,
        "voice_profile": voice_profile_path,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    (proj / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    acts = [
        {
            "id": "act1",
            "title": "Hook",
            "scene_id": "s1-hook",
            "chunks": [
                {"id": "a1_1", "text": f"Here is the core idea behind {title}.", "rate": "+0%", "pitch": "-1Hz", "pause_after": 0.35, "firm_ending": False},
                {"id": "a1_2", "text": "Replace these starter lines with your approved narration.", "rate": "+0%", "pitch": "-1Hz", "pause_after": 0.70, "firm_ending": False},
            ],
        },
        {
            "id": "act2",
            "title": "Closing",
            "scene_id": "s2-close",
            "chunks": [
                {"id": "a2_1", "text": "Keep the ending short, concrete, and direct.", "rate": "-2%", "pitch": "-2Hz", "pause_after": 0.40, "firm_ending": False},
                {"id": "a2_2", "text": "Close on one firm takeaway sentence.", "rate": "-3%", "pitch": "-4Hz", "pause_after": 0.0, "firm_ending": True},
            ],
        },
    ]
    save_script(str(proj), title=title, acts=acts, voice=voice_profile_path or None, apply_tech_pronunciations=bool(preset.get("apply_tech_pronunciations", False)))

    guardrails = "\n".join(f"- {g}" for g in preset.get("claim_guardrails", []))
    banned = "\n".join(f"- {x}" for x in preset.get("banned_defaults", []))
    (proj / "SPEC.md").write_text(
        f"# SPEC — {title}\n\n"
        f"- **Preset:** `{preset['id']}` · **Format:** `{fmt}` (`{w}×{h}`, `30 fps`)\n"
        f"- **Palette:** bg `{p['bg']}`, card `{p['card']}`, border `{p['border']}`, fg `{p['fg']}`, muted `{p['muted']}`, accent `{p['accent_focal']}`\n"
        f"- **Fonts:** `{f['display']}` / `{f['body']}` / `{f['mono']}` (floor `>= {f['min_px_1080p']} px`)\n\n"
        f"## Banned Defaults\n{banned}\n\n## Guardrails\n{guardrails}\n",
        encoding="utf-8",
    )
    (proj / "PUBLISH.md").write_text(
        f"# Publish Pack — {title}\n\n## Title\n{title}\n\n"
        "<!-- AUTO:START -->\n_Run publish_draft to populate verified chapters and credits._\n<!-- AUTO:END -->\n",
        encoding="utf-8",
    )

    s1_html = f"""<template>
  <style>
    #root {{ position: absolute; inset: 0; background: {p['bg']}; overflow: hidden; font-family: "{f['body']}", sans-serif; color: {p['fg']}; }}
    .s1-wrap {{ position: absolute; left: {left}px; top: {220 if fmt == '16:9' else 340}px; width: {cw}px; display: flex; flex-direction: column; gap: 34px; }}
    .s1-kicker {{ font-family: "{f['mono']}", monospace; font-size: 29px; font-weight: 600; color: {p['accent_text']}; text-transform: uppercase; letter-spacing: 0.04em; white-space: nowrap; }}
    .s1-rule {{ width: 180px; height: 6px; border-radius: 3px; background: {p['accent_focal']}; transform-origin: left center; }}
    .s1-title {{ font-family: "{f['display']}", sans-serif; font-size: {headline_size}px; font-weight: 700; letter-spacing: -0.025em; line-height: 1.12; color: {p['fg']}; }}
    .s1-card {{ margin-top: 16px; background: {p['card']}; border: 1px solid {p['border']}; border-radius: 14px; padding: 36px 40px; display: flex; flex-direction: column; gap: 14px; box-shadow: inset 0 1px 0 rgba(255,255,255,0.04); }}
    .s1-sub {{ font-size: 34px; font-weight: 500; color: {p['fg']}; }}
    .s1-meta {{ font-family: "{f['mono']}", monospace; font-size: 29px; color: {p['muted']}; }}
  </style>
  <div id="root" data-composition-id="s1-hook" data-width="{w}" data-height="{h}">
    <div id="s1-main-clip" class="clip" data-start="0" data-duration="6.00" data-track-index="1">
      <div class="s1-wrap">
        <div id="s1-kicker" class="s1-kicker">{esc_wm}</div>
        <div id="s1-rule" class="s1-rule"></div>
        <div id="s1-title" class="s1-title" data-var-text="videoTitle">{esc_title}</div>
        <div id="s1-card" class="s1-card">
          <div class="s1-sub">Ready for approved script and synced visuals.</div>
          <div class="s1-meta">{esc_url}</div>
        </div>
      </div>
    </div>
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    gsap.set("#s1-card", {{ opacity: 0.35, y: 12 }});
    tl.fromTo("#s1-rule", {{ scaleX: 0.25 }}, {{ scaleX: 1, duration: 0.5, ease: "expo.out" }}, 0.0);
    tl.fromTo("#s1-title", {{ opacity: 0.9, y: 8 }}, {{ opacity: 1, y: 0, duration: 0.4, ease: "power3.out" }}, 0.0);
    tl.to("#s1-card", {{ opacity: 1, y: 0, borderColor: "{p['input']}", duration: 0.42, ease: "expo.out" }}, 1.8);
    tl.to("#s1-rule", {{ scaleX: 1.4, duration: 0.36, ease: "power3.out" }}, 3.8);
    tl.to("#s1-card", {{ borderColor: "{p['accent_focal']}", duration: 0.35, ease: "power2.out" }}, 4.2);
    window.__timelines["s1-hook"] = tl;
  </script>
</template>
"""
    (proj / "compositions/s1-hook.html").write_text(s1_html, encoding="utf-8")

    s2_html = f"""<template>
  <style>
    #root {{ position: absolute; inset: 0; background: {p['bg']}; overflow: hidden; font-family: "{f['body']}", sans-serif; color: {p['fg']}; }}
    .s2-center {{ position: absolute; inset: 0; padding: 0 {(w - cw) // 2}px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 34px; text-align: center; }}
    .s2-wordmark {{ font-family: "{f['display']}", sans-serif; font-size: {wm_size}px; font-weight: 700; letter-spacing: -0.03em; color: {p['fg']}; line-height: 1.05; }}
    .s2-cta {{ font-family: "{f['mono']}", monospace; font-size: 31px; font-weight: 500; color: {p['fg']}; background: {p['card']}; border: 1px solid {p['border']}; border-radius: 12px; padding: 20px 34px; max-width: {cw}px; }}
    .s2-prompt {{ color: {p['accent_text']}; margin-right: 12px; }}
    .s2-meta {{ font-family: "{f['mono']}", monospace; font-size: 29px; color: {p['accent_text']}; max-width: {cw}px; }}
    .s2-sub {{ color: {p['muted']}; }}
  </style>
  <div id="root" data-composition-id="s2-close" data-width="{w}" data-height="{h}">
    <div id="s2-main-clip" class="clip" data-start="0" data-duration="6.50" data-track-index="1">
      <div id="s2-endcard" class="s2-center" data-beat="endcard" data-hold>
        <div id="s2-wordmark" class="s2-wordmark" data-var-text="brandWordmark">{esc_wm}</div>
        <div id="s2-cta" class="s2-cta">{prefix_html}<span data-var-text="ctaCommand">{esc_cta}</span></div>
        <div id="s2-meta" class="s2-meta"><span data-var-text="siteUrl">{esc_url}</span> · <span class="s2-sub">{html.escape(b['meta_suffix'])}</span></div>
      </div>
    </div>
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    gsap.set("#s2-cta", {{ opacity: 0, y: 12 }});
    gsap.set("#s2-meta", {{ opacity: 0 }});
    tl.fromTo("#s2-wordmark", {{ opacity: 0.85, y: 8 }}, {{ opacity: 1, y: 0, duration: 0.42, ease: "expo.out" }}, 0.0);
    tl.to("#s2-cta", {{ opacity: 1, y: 0, duration: 0.38, ease: "power4.out" }}, 0.9);
    tl.to("#s2-meta", {{ opacity: 1, duration: 0.32, ease: "power3.out" }}, 1.65);
    window.__timelines["s2-close"] = tl;
  </script>
</template>
"""
    (proj / "compositions/s2-close.html").write_text(s2_html, encoding="utf-8")

    vars_json = json.dumps(
        [
            {"id": "videoTitle", "type": "string", "label": "Video Title", "default": title},
            {"id": "brandWordmark", "type": "string", "label": "Brand / Channel", "default": b["wordmark"]},
            {"id": "ctaCommand", "type": "string", "label": "CTA / Command", "default": b["cta_command"]},
            {"id": "siteUrl", "type": "string", "label": "Site / Link", "default": b["site_url"]},
        ],
        ensure_ascii=False,
    )
    bgm_tag = (
        f'      <audio id="bgm" class="clip" src="assets/bgm/track.mp3" data-start="0" data-duration="12.50" data-track-index="3" data-volume="{b["default_bgm_volume"]}" data-fade-in="0.8" data-fade-out="2.2"></audio>'
        if has_bgm
        else "      <!-- Optional Track 3: drop assets/bgm/track.mp3 and mount #bgm -->"
    )
    index_html = f"""<!doctype html>
<html lang="en" data-composition-variables='{html.escape(vars_json, quote=True)}'>
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={w}, height={h}" />
    <title>{esc_title}</title>
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
    <style>
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body, #root {{ position: relative; width: {w}px; height: {h}px; overflow: hidden; background: {p['bg']}; color: {p['fg']}; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="12.50" data-width="{w}" data-height="{h}">
      <div id="s1-hook" data-composition-id="s1-hook" data-composition-src="compositions/s1-hook.html" data-start="0" data-duration="6.00" data-track-index="1" data-track-kind="graphics" data-width="{w}" data-height="{h}" style="position: absolute; inset: 0; z-index: 1"></div>
      <div id="s2-close" data-composition-id="s2-close" data-composition-src="compositions/s2-close.html" data-start="6.00" data-duration="6.50" data-track-index="1" data-track-kind="graphics" data-width="{w}" data-height="{h}" style="position: absolute; inset: 0; z-index: 2"></div>
{bgm_tag}
    </div>
    <script>window.__timelines["main"] = gsap.timeline({{ paused: true }});</script>
  </body>
</html>
"""
    (proj / "index.html").write_text(index_html, encoding="utf-8")
    return {"project": str(proj), "slug": safe_slug, "preset": preset["id"], "format": fmt, "has_bgm": has_bgm}


def save_script(
    project_dir: str,
    title: str | None = None,
    acts: list[dict] | None = None,
    voice: str | None = None,
    apply_tech_pronunciations: bool | None = None,
    vo_offset_sec: float | None = None,
    end_hold_sec: float | None = None,
) -> dict:
    proj = Path(project_dir).expanduser().resolve()
    sp = proj / "script.json"
    existing = json.loads(sp.read_text(encoding="utf-8")) if sp.is_file() else {"schema_version": 1, "acts": []}
    if title is not None:
        existing["title"] = title
    if acts is not None:
        existing["acts"] = acts
    if voice is not None:
        existing["voice_profile"] = voice
    if apply_tech_pronunciations is not None:
        existing["apply_tech_pronunciations"] = bool(apply_tech_pronunciations)
    if vo_offset_sec is not None:
        existing["vo_offset_sec"] = float(vo_offset_sec)
    if end_hold_sec is not None:
        existing["end_hold_sec"] = float(end_hold_sec)

    warnings = []
    total_words = 0
    for act in existing.get("acts", []):
        for ch in act.get("chunks", []):
            wc = len(ch.get("text", "").split())
            total_words += wc
            if wc > 22:
                warnings.append(f"Chunk {ch.get('id')} has {wc} words (~{wc / 2.6:.1f}s) — consider splitting below 7.8s.")

    sp.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")

    md_lines = [f"# Script — {existing.get('title', proj.name)}", ""]
    for act in existing.get("acts", []):
        md_lines.append(f"## {act.get('title', act['id'])}")
        for ch in act.get("chunks", []):
            md_lines.append(ch.get("text", "").strip())
            md_lines.append("")
    (proj / "SCRIPT.md").write_text("\n".join(md_lines).rstrip() + "\n", encoding="utf-8")

    return {
        "project": str(proj),
        "script_json": str(sp),
        "script_md": str(proj / "SCRIPT.md"),
        "acts": len(existing.get("acts", [])),
        "total_words": total_words,
        "warnings": warnings,
    }


def extract_sync(
    env: StudioEnv,
    project_dir: str,
    log: Callable[[str], None] | None = None,
    skip_whisper: bool = False,
    whisper_model: str = "tiny.en",
    language: str = "en",
) -> dict:
    proj = Path(project_dir).expanduser().resolve()
    script_cfg = json.loads((proj / "script.json").read_text(encoding="utf-8")) if (proj / "script.json").is_file() else {}
    vo_offset = float(script_cfg.get("vo_offset_sec", 0.30))
    end_hold = float(script_cfg.get("end_hold_sec", 4.20))

    vo_path = proj / "assets" / "audio" / "vo.wav"
    timings_path = proj / "assets" / "audio" / "timings.json"
    if not timings_path.is_file():
        raise FileNotFoundError(f"timings.json not found: {timings_path}")
    timings = json.loads(timings_path.read_text(encoding="utf-8"))
    if not timings:
        raise ValueError("timings.json is empty")

    vo_dur = _probe_duration(env.ffprobe_bin, vo_path) or float(timings[-1]["end"])
    total_dur = round(vo_offset + vo_dur + end_hold, 2)

    acts_ordered: list[dict] = []
    for entry in timings:
        aid = entry["act"]
        if not acts_ordered or acts_ordered[-1]["act"] != aid:
            acts_ordered.append(
                {
                    "act": aid,
                    "title": entry.get("act_title", aid),
                    "scene_id": entry.get("scene_id", aid),
                    "vo_start": float(entry["start"]),
                    "vo_end": float(entry["end"]),
                }
            )
        else:
            acts_ordered[-1]["vo_end"] = float(entry["end"])

    scenes = []
    for i, a in enumerate(acts_ordered):
        g_start = 0.0 if i == 0 else round(((acts_ordered[i - 1]["vo_end"] + a["vo_start"]) / 2.0) + vo_offset, 2)
        g_end = round(((a["vo_end"] + acts_ordered[i + 1]["vo_start"]) / 2.0) + vo_offset, 2) if i + 1 < len(acts_ordered) else total_dur
        scenes.append(
            {
                "act": a["act"],
                "title": a["title"],
                "scene_id": a["scene_id"],
                "start": g_start,
                "end": g_end,
                "duration": round(g_end - g_start, 2),
                "chapter": f"{_fmt_ts(g_start)} {a['title']}",
            }
        )

    words: list[dict] = []
    srt_path = proj / "assets" / "audio" / "captions.srt"
    if not skip_whisper:
        if not env.whisper_bin:
            raise RuntimeError("Whisper CLI not found (pass skip_whisper=true or install openai-whisper).")
        if not vo_path.is_file():
            raise FileNotFoundError(f"VO WAV not found: {vo_path}")
        if log:
            log(f"Running Whisper ({whisper_model}) on {vo_path.name}")
        with tempfile.TemporaryDirectory(prefix="vsmcp_sync_") as tmpdir:
            subprocess.run(
                [
                    env.whisper_bin, str(vo_path),
                    "--model", whisper_model,
                    "--language", language,
                    "--word_timestamps", "True",
                    "--output_format", "all",
                    "--output_dir", tmpdir,
                    "--verbose", "False",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            w_srt = Path(tmpdir) / f"{vo_path.stem}.srt"
            w_json = Path(tmpdir) / f"{vo_path.stem}.json"
            if w_srt.is_file():
                shutil.copy2(w_srt, srt_path)
            if w_json.is_file():
                wdata = json.loads(w_json.read_text(encoding="utf-8"))
                for seg in wdata.get("segments", []):
                    for wd in seg.get("words", []):
                        gt = round(float(wd["start"]) + vo_offset, 3)
                        ge = round(float(wd["end"]) + vo_offset, 3)
                        target = scenes[-1]
                        for sc in scenes:
                            if sc["start"] <= gt < sc["end"]:
                                target = sc
                                break
                        words.append(
                            {
                                "word": wd["word"].strip(),
                                "scene_id": target["scene_id"],
                                "local_start": round(gt - target["start"], 3),
                                "global_start": gt,
                                "global_end": ge,
                            }
                        )

    sync = {
        "vo_offset_sec": vo_offset,
        "vo_duration_sec": round(vo_dur, 3),
        "end_hold_sec": end_hold,
        "total_duration_sec": total_dur,
        "scenes": scenes,
        "chapters": [s["chapter"] for s in scenes],
        "words": words,
    }
    sync_out = proj / "assets" / "audio" / "sync.json"
    sync_out.write_text(json.dumps(sync, indent=2) + "\n", encoding="utf-8")
    return {
        "sync_json": str(sync_out),
        "captions_srt": str(srt_path) if srt_path.is_file() else None,
        "total_duration_sec": total_dur,
        "scenes": scenes,
        "chapters": sync["chapters"],
        "word_count": len(words),
    }


def run_qa(
    env: StudioEnv,
    project_dir: str,
    capture_review_sheets: bool = False,
    mp4_path: str | None = None,
) -> dict:
    if not env.hyperframes_bin:
        raise RuntimeError("HyperFrames CLI not found (install hyperframes or set STUDIO_HYPERFRAMES_BIN).")
    proj = Path(project_dir).expanduser().resolve()
    proc = subprocess.run([env.hyperframes_bin, "check", "--json"], cwd=str(proj), capture_output=True, text=True)
    idx = proc.stdout.find("{")
    if idx < 0:
        raise RuntimeError(f"hyperframes check produced no JSON (exit {proc.returncode}): {proc.stderr.strip()}")
    data = json.loads(proc.stdout[idx:])
    sections = ("lint", "runtime", "layout", "contrast", "craft", "audio")
    summary = {s: {"ok": (data.get(s) or {}).get("ok"), "errors": (data.get(s) or {}).get("errorCount", 0), "warnings": (data.get(s) or {}).get("warningCount", 0)} for s in sections}
    total_err = sum(v["errors"] for v in summary.values())
    total_warn = sum(v["warnings"] for v in summary.values())

    sheets: list[str] = []
    if capture_review_sheets:
        sp = subprocess.run([env.hyperframes_bin, "snapshot", "--review"], cwd=str(proj), capture_output=True, text=True)
        if sp.returncode != 0:
            raise RuntimeError(f"snapshot --review failed: {sp.stderr.strip() or sp.stdout[-500:]}")
        for line in sp.stdout.splitlines():
            if "review-" in line and ".jpg" in line:
                m = re.search(r"(/[^\s]+review-[^\s]+\.jpg)", line)
                if m:
                    sheets.append(m.group(1))

    audio_report = None
    if mp4_path:
        mp = Path(mp4_path).expanduser().resolve()
        if not mp.is_file():
            raise FileNotFoundError(f"MP4 not found: {mp}")
        ap = subprocess.run([env.hyperframes_bin, "audio", str(mp), "--json"], cwd=str(proj), capture_output=True, text=True)
        ai = ap.stdout.find("{")
        audio_report = json.loads(ap.stdout[ai:]) if ai >= 0 else {"exit": ap.returncode, "output": ap.stdout.strip()}

    return {
        "ok": bool(data.get("ok")) and total_err == 0,
        "report_id": (data.get("saved") or {}).get("id", "unsaved"),
        "errors": total_err,
        "warnings": total_warn,
        "sections": summary,
        "review_sheets": sheets,
        "mp4_audio_report": audio_report,
    }


def preview_project(
    env: StudioEnv,
    project_dir: str,
    action: str = "status",
    port: int | None = None,
) -> dict:
    if not env.hyperframes_bin:
        raise RuntimeError("HyperFrames CLI not found.")
    if action not in ("start", "stop", "status"):
        raise ValueError("action must be 'start', 'stop', or 'status'")
    proj = Path(project_dir).expanduser().resolve()
    cmd = [env.hyperframes_bin, "preview", str(proj)]
    if action == "start":
        cmd.append("--background")
        if port:
            cmd.extend(["--port", str(port)])
    elif action == "stop":
        cmd.append("--stop")
    else:
        cmd.append("--status")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    out = (proc.stdout + "\n" + proc.stderr).strip()
    url_m = re.search(r"(http://127\.0\.0\.1:\d+[^\s]*)", out)
    return {
        "action": action,
        "ok": proc.returncode == 0,
        "url": url_m.group(1) if url_m else None,
        "output": out[-1200:],
    }


def render_video(
    env: StudioEnv,
    project_dir: str,
    log: Callable[[str], None],
    output_path: str | None = None,
) -> dict:
    if not env.hyperframes_bin:
        raise RuntimeError("HyperFrames CLI not found.")
    proj = Path(project_dir).expanduser().resolve()
    cmd = [env.hyperframes_bin, "render"]
    if output_path:
        cmd.extend(["--output", str(Path(output_path).expanduser().resolve())])
    log(f"Rendering {proj.name} with HyperFrames")
    proc = subprocess.run(cmd, cwd=str(proj), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"hyperframes render failed: {proc.stderr[-800:] or proc.stdout[-800:]}")
    out_mp4 = Path(output_path).expanduser().resolve() if output_path else None
    audio_report = None
    if out_mp4 and out_mp4.is_file():
        ap = subprocess.run([env.hyperframes_bin, "audio", str(out_mp4), "--json"], cwd=str(proj), capture_output=True, text=True)
        ai = ap.stdout.find("{")
        if ai >= 0:
            audio_report = json.loads(ap.stdout[ai:])
    return {
        "project": str(proj),
        "output_path": str(out_mp4) if out_mp4 else None,
        "audio_report": audio_report,
        "log_tail": proc.stdout[-600:],
    }


def _extract_chapters_and_duration(proj: Path) -> tuple[float, list[str]]:
    sync_path = proj / "assets" / "audio" / "sync.json"
    if sync_path.is_file():
        sync = json.loads(sync_path.read_text(encoding="utf-8"))
        return float(sync["total_duration_sec"]), list(sync.get("chapters", []))
    idx_html = (proj / "index.html").read_text(encoding="utf-8")
    dm = re.search(r'data-composition-id="main"[^>]*data-duration="([0-9.]+)"', idx_html)
    total_dur = float(dm.group(1)) if dm else 0.0
    chapters = []
    for m in re.finditer(r'data-composition-id="([^"]+)"[^>]*data-composition-src="[^"]+"[^>]*data-start="([0-9.]+)"', idx_html):
        cid, start = m.group(1), float(m.group(2))
        label = cid.split("-", 1)[1].replace("-", " ").title() if "-" in cid else cid
        chapters.append(f"{_fmt_ts(start)} {label}")
    return total_dur, chapters


def _collect_credits(proj: Path) -> list[str]:
    credits = []
    for rel in ("assets/bgm/CREDITS.md", "assets/sfx/CREDITS.md"):
        p = proj / rel
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            if "Attribution line:" in line or ("CC BY" in line and "freesound" in line):
                cleaned = re.sub(r"^\s*[-*]\s*\*\*Attribution line:\*\*\s*", "", line).strip().strip("`")
                cleaned = cleaned.replace("Attribution line:", "").strip(" `*")
                if cleaned:
                    credits.append(cleaned)
    return credits


def publish_draft(
    env: StudioEnv,
    project_dir: str,
    mp4_path: str | None = None,
    webhook_url: str | None = None,
) -> dict:
    proj = Path(project_dir).expanduser().resolve()
    total_dur, chapters = _extract_chapters_and_duration(proj)
    credits = _collect_credits(proj)
    lines = ["### Chapters", "```text", *chapters, "```"]
    if credits:
        lines.extend(["", "### Credits (required on publish)", *[f"- {c}" for c in credits]])
    auto_block = "<!-- AUTO:START -->\n" + "\n".join(lines) + "\n<!-- AUTO:END -->"

    pub_path = proj / "PUBLISH.md"
    if pub_path.is_file():
        old = pub_path.read_text(encoding="utf-8")
        if "<!-- AUTO:START -->" in old and "<!-- AUTO:END -->" in old:
            new = re.sub(r"<!-- AUTO:START -->.*?<!-- AUTO:END -->", auto_block, old, flags=re.S)
        else:
            new = old.rstrip() + "\n\n" + auto_block + "\n"
    else:
        new = f"# Publish Pack — {proj.name}\n\n{auto_block}\n"
    pub_path.write_text(new, encoding="utf-8")

    webhook_status = None
    if webhook_url:
        meta = json.loads((proj / "meta.json").read_text(encoding="utf-8")) if (proj / "meta.json").is_file() else {}
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "slug": proj.name,
            "title": meta.get("title", proj.name),
            "preset": meta.get("preset", "unknown"),
            "duration_sec": total_dur,
            "mp4_path": str(Path(mp4_path).resolve()) if mp4_path else None,
            "publish_md_path": str(pub_path),
            "chapters": chapters,
            "credits": credits,
        }
        req = urllib.request.Request(
            webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            webhook_status = resp.status

    return {
        "publish_md": str(pub_path),
        "duration_sec": total_dur,
        "chapters": chapters,
        "credits": credits,
        "webhook_status": webhook_status,
    }
