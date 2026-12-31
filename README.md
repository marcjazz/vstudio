# video-studio-mcp

Standalone Model Context Protocol (MCP) server and multi-agent plugin for building HyperFrames videos through plain conversation. It requires zero core Python dependencies and exposes both stdio and Streamable HTTP transports.

## What it includes

- 15 MCP tools (`check_environment`, `list_presets`, `create_preset`, `list_voices`, `register_voice`, `create_project`, `save_script`, `build_voiceover`, `audit_voiceover`, `extract_sync`, `run_qa`, `preview_project`, `render_video`, `publish_draft`, `get_job_status`).
- Single-worker async job queue so heavy CPU jobs (`build_voiceover`, `audit_voiceover`, `extract_sync`, `render_video`) run one at a time and do not exhaust laptop RAM.
- Clean user-data isolation via `STUDIO_HOME` (defaults to `~/.video-studio`). Registered voices, custom presets, default projects, jobs, and YouTube OAuth secrets never touch the repo.
- Three built-in presets bundled inside the Python package (`src/video_studio_mcp/presets/`): `authkestra`, `authkestra-vault`, and `editorial-general` (non-coding preset for KDP books, essays, and education channels).
- Distribution configs for Antigravity (`plugin/`), Official MCP Registry (`server.json`), Claude Code (`.claude-plugin/` + `.mcp.json`), Docker (`Dockerfile` + `docker-compose.yml`), and GitHub Actions (`.github/workflows/ci.yml`).

## Quick start

### Option 1: Local via `uvx` (zero manual venv)

```bash
uvx --from git+https://github.com/Authkestra/video-studio-mcp video-studio-mcp
```

Or install locally for development:

```bash
pip install -e .
video-studio-mcp
```

### Option 2: Docker stdio (zero host toolchain)

Run the MCP server inside a container with a persistent volume for voices and projects:

```bash
docker build -t ghcr.io/authkestra/video-studio-mcp:latest .
docker run -i --rm -v video-studio-data:/studio -e STUDIO_HOME=/studio ghcr.io/authkestra/video-studio-mcp:latest
```

To bake local ONNX voice cloning and Whisper into the image:

```bash
docker build --build-arg INSTALL_EXTRAS=voice,sync -t ghcr.io/authkestra/video-studio-mcp:full .
```

### Option 3: Docker Compose Streamable HTTP

Starts the server at `http://127.0.0.1:8765/mcp` and a health check at `http://127.0.0.1:8765/healthz`. Set `STUDIO_MCP_TOKEN` to require `Authorization: Bearer <token>`.

```bash
STUDIO_MCP_TOKEN=change-me docker compose up -d
```

Start the optional local Activepieces container alongside it:

```bash
docker compose --profile automation up -d
```

You can also run Streamable HTTP directly from Python without Docker:

```bash
video-studio-mcp --http --host 127.0.0.1 --port 8765
```

## Agent client setup

Portable MCP snippets live in [`configs/`](configs/):

- [`configs/mcp-local-dev.json`](configs/mcp-local-dev.json): local editable install (`python3 -m video_studio_mcp`).
- [`configs/mcp-docker-stdio.json`](configs/mcp-docker-stdio.json): containerized stdio execution.
- [`configs/mcp-docker-http.json`](configs/mcp-docker-http.json): Streamable HTTP client entry.

For Antigravity plugin installation and Marketplace publishing across Antigravity, the Official MCP Registry, Claude Code, and `skills.sh`, see [`MARKETPLACE.md`](MARKETPLACE.md).

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `STUDIO_HOME` | `~/.video-studio` | Voices, custom presets, default projects, jobs, secrets |
| `STUDIO_VOICE_PYTHON` | auto-detected | Python interpreter with `onnxruntime`, `numpy`, `soundfile`, `huggingface-hub` |
| `STUDIO_EDGE_PYTHON` | auto-detected | Python interpreter with `edge-tts` |
| `STUDIO_FFMPEG_BIN` | `ffmpeg` on `PATH` | FFmpeg binary |
| `STUDIO_FFPROBE_BIN` | `ffprobe` on `PATH` | FFprobe binary |
| `STUDIO_WHISPER_BIN` | `whisper` on `PATH` | OpenAI Whisper CLI |
| `STUDIO_HYPERFRAMES_BIN` | `hyperframes` on `PATH` | HyperFrames CLI |
| `STUDIO_MCP_HOST` | `127.0.0.1` | Default bind host for `--http` |
| `STUDIO_MCP_PORT` | `8765` | Default bind port for `--http` |
| `STUDIO_MCP_TOKEN` | unset | Optional Bearer token required on `POST /mcp` |
| `STUDIO_MCP_CORS_ORIGIN` | unset | Optional explicit origin for `Access-Control-Allow-Origin` |
| `STUDIO_MCP_VERBOSE` | unset | Set to `1` to print HTTP access logs on stderr |

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

<!-- mcp-name: io.github.authkestra/video-studio-mcp -->
