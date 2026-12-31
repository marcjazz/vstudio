---
name: video-studio
description: Use when creating, scripting, narrating, auditing, syncing, previewing, rendering, or publishing videos through the video-studio-mcp server — for Authkestra, Authkestra Vault (akv), or non-coding channels (KDP books, essays, education).
---

# Video Studio (Zero-Python MCP Workflow)

Drive every step through `video-studio-mcp` tools rather than asking the user to run Python scripts or edit JSON files manually.

## End-to-End Flow

1. **Preflight:** Call `check_environment` once per session. If optional tools (`voice_conversion_onnx` or `whisper`) are missing, tell the user clearly and offer direct TTS (`no_convert: true`) or `skip_whisper: true`.
2. **Preset & Voice:**
   - Call `list_presets` (or `create_preset` for a new niche channel — non-coding presets keep `apply_tech_pronunciations: false`).
   - Call `list_voices` (or `register_voice` with the user's raw 20–60 s phone recording; never commit voices to Git).
3. **Scaffold & Draft Script:**
   - Call `create_project(slug, title, preset, format, voice?)`.
   - Draft concise, factual prose and save with `save_script` (keep each chunk `<= 22` words / `<= 7.8 s` and set `firm_ending: true` on the final line so pitch drops cleanly onto a period).
   - **Approval gate:** Show the user the script and wait for sign-off before running narration.
4. **Narrate & Audit (Serialized Background Jobs):**
   - Call `build_voiceover(project, dry_run=true)` first to confirm cache plan and pronunciations.
   - Call `build_voiceover(project)` and poll `get_job_status(job_id)` until `completed`.
   - Call `audit_voiceover(project)` (if Whisper is available) and inspect flagged mismatched words. Fix single chunks via `save_script` + `build_voiceover(only_chunks=[...])`.
5. **Sync & Build Scenes:**
   - Call `extract_sync(project)` after narration completes (never run Whisper concurrently with ONNX).
   - Write crisp, deterministic HyperFrames scenes in `compositions/` (`>= 29 px` font floor at 1080p, `gsap.set` for initial hidden states, `immediateRender: false` on repeated `fromTo`, `white-space: pre` per code line only, `data-hold` only on the final end card).
6. **QA Gate & Live Preview:**
   - Call `run_qa(project, capture_review_sheets=true)` and require `ok: true`, `0` errors, and `0` warnings.
   - Open every returned review sheet path with `read_file` to check visual quality and 360 px mobile legibility.
   - Call `preview_project(project, action="start")` and stop for user approval before rendering.
7. **Render & Publish Pack:**
   - After user approval, call `render_video(project, output_path)` and wait via `get_job_status`.
   - Call `publish_draft(project, mp4_path, webhook_url?)` to update `PUBLISH.md` with verified YouTube chapters and required music/SFX credits.
