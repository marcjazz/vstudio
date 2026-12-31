"""Zero-dependency JSON-RPC 2.0 MCP server exposing 15 video studio tools.

Transports:
- Default: stdio (only valid JSON-RPC lines on stdout; diagnostics on stderr).
- Optional Streamable HTTP: `--http [--host HOST] [--port PORT]` serving
  `POST /mcp` and `GET /healthz` (optional `STUDIO_MCP_TOKEN` bearer auth).

Heavy CPU tasks (build_voiceover, audit_voiceover, extract_sync, render_video)
run serialized through a single-worker JobManager to protect laptop RAM.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import __version__
from .config import check_environment, discover_env
from .jobs import JobManager
from .narration import audit_voiceover, build_voiceover_plan, run_build_voiceover
from .studio import (
    create_preset,
    create_project,
    extract_sync,
    list_presets,
    preview_project,
    publish_draft,
    render_video,
    run_qa,
    save_script,
)
from .voices import list_voices, register_voice

SUPPORTED_PROTOCOLS = ("2025-03-26", "2024-11-05")

TOOLS: list[dict[str, Any]] = [
    {
        "name": "check_environment",
        "description": "Verify available studio binaries (FFmpeg, FFprobe, HyperFrames, Edge TTS, optional ONNX voice cloning, optional Whisper) and STUDIO_HOME layout.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_presets",
        "description": "List built-in and user-created brand/niche presets (developer and non-coding).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "create_preset",
        "description": "Create a custom brand/niche preset JSON in STUDIO_HOME/presets/ (zero manual JSON editing).",
        "inputSchema": {
            "type": "object",
            "required": ["preset_id", "name"],
            "properties": {
                "preset_id": {"type": "string", "description": "Kebab-case identifier (e.g., kdp-habits)."},
                "name": {"type": "string", "description": "Display name for the channel or brand."},
                "category": {"type": "string", "default": "general-non-coding"},
                "accent_focal": {"type": "string", "default": "#f59e0b"},
                "accent_text": {"type": "string", "default": "#fbbf24"},
                "display_font": {"type": "string", "default": "Playfair Display"},
                "body_font": {"type": "string", "default": "Inter"},
                "mono_font": {"type": "string", "default": "Space Mono"},
                "wordmark": {"type": "string"},
                "cta_command": {"type": "string", "default": "See links in description"},
                "site_url": {"type": "string", "default": "Link in description"},
                "apply_tech_pronunciations": {"type": "boolean", "default": False},
                "claim_guardrails": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "list_voices",
        "description": "List registered voice profiles stored in STUDIO_HOME/voices/.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "register_voice",
        "description": "Clean a raw audio recording with FFmpeg, extract the best speech-dense 8s reference window, and register a reusable voice profile in STUDIO_HOME/voices/.",
        "inputSchema": {
            "type": "object",
            "required": ["name", "audio_path"],
            "properties": {
                "name": {"type": "string", "description": "Creator name (e.g., Marco)."},
                "audio_path": {"type": "string", "description": "Path to raw 20-60s voice recording."},
                "extra_audio_path": {"type": "string", "description": "Optional secondary reference clip for blending."},
                "primary_weight": {"type": "number", "default": 0.7},
                "driver_voice": {"type": "string", "default": "en-US-AndrewMultilingualNeural"},
            },
        },
    },
    {
        "name": "create_project",
        "description": "Scaffold a contract-clean HyperFrames video project (16:9 or 9:16) from a preset.",
        "inputSchema": {
            "type": "object",
            "required": ["slug", "title"],
            "properties": {
                "slug": {"type": "string"},
                "title": {"type": "string"},
                "preset": {"type": "string", "default": "editorial-general"},
                "format": {"type": "string", "enum": ["16:9", "9:16"], "default": "16:9"},
                "out_dir": {"type": "string", "description": "Optional parent folder (defaults to STUDIO_HOME/projects)."},
                "voice": {"type": "string", "description": "Optional registered voice id or profile.json path."},
                "bgm_path": {"type": "string", "description": "Optional background music file to copy into assets/bgm/track.mp3."},
            },
        },
    },
    {
        "name": "save_script",
        "description": "Validate chunk lengths and atomically write script.json and SCRIPT.md for a project.",
        "inputSchema": {
            "type": "object",
            "required": ["project", "acts"],
            "properties": {
                "project": {"type": "string"},
                "title": {"type": "string"},
                "voice": {"type": "string"},
                "apply_tech_pronunciations": {"type": "boolean"},
                "vo_offset_sec": {"type": "number"},
                "end_hold_sec": {"type": "number"},
                "acts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["id", "chunks"],
                        "properties": {
                            "id": {"type": "string"},
                            "title": {"type": "string"},
                            "scene_id": {"type": "string"},
                            "chunks": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "required": ["id", "text"],
                                    "properties": {
                                        "id": {"type": "string"},
                                        "text": {"type": "string"},
                                        "spoken": {"type": "string"},
                                        "rate": {"type": "string"},
                                        "pitch": {"type": "string"},
                                        "pause_after": {"type": "number"},
                                        "firm_ending": {"type": "boolean"},
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
    },
    {
        "name": "build_voiceover",
        "description": "Synthesize and master content-cached V2 narration. Set dry_run=true for instant synchronous cache plan; otherwise submits a serialized background job.",
        "inputSchema": {
            "type": "object",
            "required": ["project"],
            "properties": {
                "project": {"type": "string"},
                "voice": {"type": "string"},
                "only_chunks": {"type": "array", "items": {"type": "string"}},
                "force": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False},
                "no_convert": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "audit_voiceover",
        "description": "Run Whisper ASR on rendered act WAVs and diff normalized words against script.json to flag mispronunciations automatically. Submits a serialized background job.",
        "inputSchema": {
            "type": "object",
            "required": ["project"],
            "properties": {
                "project": {"type": "string"},
                "whisper_model": {"type": "string", "default": "tiny.en"},
                "language": {"type": "string", "default": "en"},
                "sync": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "extract_sync",
        "description": "Compute mid-gap scene cuts, YouTube chapters, captions.srt, and Whisper word triggers. Runs synchronously when skip_whisper=true; otherwise submits a serialized background job.",
        "inputSchema": {
            "type": "object",
            "required": ["project"],
            "properties": {
                "project": {"type": "string"},
                "skip_whisper": {"type": "boolean", "default": False},
                "whisper_model": {"type": "string", "default": "tiny.en"},
                "language": {"type": "string", "default": "en"},
            },
        },
    },
    {
        "name": "run_qa",
        "description": "Run hyperframes check --json, optional snapshot --review sheets, and optional post-render MP4 audio check.",
        "inputSchema": {
            "type": "object",
            "required": ["project"],
            "properties": {
                "project": {"type": "string"},
                "capture_review_sheets": {"type": "boolean", "default": False},
                "mp4_path": {"type": "string"},
            },
        },
    },
    {
        "name": "preview_project",
        "description": "Start, stop, or inspect the background HyperFrames live preview server.",
        "inputSchema": {
            "type": "object",
            "required": ["project"],
            "properties": {
                "project": {"type": "string"},
                "action": {"type": "string", "enum": ["start", "stop", "status"], "default": "status"},
                "port": {"type": "integer"},
            },
        },
    },
    {
        "name": "render_video",
        "description": "Render final MP4 via HyperFrames in the serialized background job queue and run post-render audio inspection.",
        "inputSchema": {
            "type": "object",
            "required": ["project"],
            "properties": {
                "project": {"type": "string"},
                "output_path": {"type": "string"},
            },
        },
    },
    {
        "name": "publish_draft",
        "description": "Update PUBLISH.md with verified YouTube chapters and required CREDITS.md attributions, and optionally notify an Activepieces webhook.",
        "inputSchema": {
            "type": "object",
            "required": ["project"],
            "properties": {
                "project": {"type": "string"},
                "mp4_path": {"type": "string"},
                "webhook_url": {"type": "string"},
            },
        },
    },
    {
        "name": "get_job_status",
        "description": "Get status, logs tail, and result for a background job (or list recent jobs when job_id is omitted).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
]


class StudioMCPServer:
    def __init__(self) -> None:
        self.env = discover_env()
        self.env.ensure_dirs()
        self.jobs = JobManager(self.env.jobs_dir)

    def dispatch_tool(self, name: str, args: dict[str, Any]) -> Any:
        # Refresh binary discovery per call in case env changed
        self.env = discover_env()
        self.env.ensure_dirs()

        if name == "check_environment":
            return check_environment()
        if name == "list_presets":
            return {"presets": list_presets(self.env)}
        if name == "create_preset":
            return create_preset(self.env, **args)
        if name == "list_voices":
            return {"voices": list_voices(self.env)}
        if name == "register_voice":
            return register_voice(self.env, **args)
        if name == "create_project":
            return create_project(
                self.env,
                slug=args["slug"],
                title=args["title"],
                preset_name=args.get("preset", "editorial-general"),
                fmt=args.get("format", "16:9"),
                out_dir=args.get("out_dir"),
                voice=args.get("voice"),
                bgm_path=args.get("bgm_path"),
            )
        if name == "save_script":
            return save_script(
                project_dir=args["project"],
                title=args.get("title"),
                acts=args.get("acts"),
                voice=args.get("voice"),
                apply_tech_pronunciations=args.get("apply_tech_pronunciations"),
                vo_offset_sec=args.get("vo_offset_sec"),
                end_hold_sec=args.get("end_hold_sec"),
            )
        if name == "build_voiceover":
            if args.get("dry_run"):
                plan = build_voiceover_plan(
                    self.env,
                    project_dir=args["project"],
                    voice=args.get("voice"),
                    only_chunks=args.get("only_chunks"),
                    force=bool(args.get("force", False)),
                    no_convert=bool(args.get("no_convert", False)),
                )
                plan.pop("_internal", None)
                return plan
            return self.jobs.submit(
                "vo",
                args["project"],
                lambda log: run_build_voiceover(
                    self.env,
                    project_dir=args["project"],
                    log=log,
                    voice=args.get("voice"),
                    only_chunks=args.get("only_chunks"),
                    force=bool(args.get("force", False)),
                    no_convert=bool(args.get("no_convert", False)),
                ),
            )
        if name == "audit_voiceover":
            if args.get("sync"):
                return audit_voiceover(
                    self.env,
                    project_dir=args["project"],
                    whisper_model=args.get("whisper_model", "tiny.en"),
                    language=args.get("language", "en"),
                )
            return self.jobs.submit(
                "audit",
                args["project"],
                lambda log: audit_voiceover(
                    self.env,
                    project_dir=args["project"],
                    log=log,
                    whisper_model=args.get("whisper_model", "tiny.en"),
                    language=args.get("language", "en"),
                ),
            )
        if name == "extract_sync":
            if args.get("skip_whisper"):
                return extract_sync(self.env, project_dir=args["project"], skip_whisper=True)
            return self.jobs.submit(
                "sync",
                args["project"],
                lambda log: extract_sync(
                    self.env,
                    project_dir=args["project"],
                    log=log,
                    skip_whisper=False,
                    whisper_model=args.get("whisper_model", "tiny.en"),
                    language=args.get("language", "en"),
                ),
            )
        if name == "run_qa":
            return run_qa(
                self.env,
                project_dir=args["project"],
                capture_review_sheets=bool(args.get("capture_review_sheets", False)),
                mp4_path=args.get("mp4_path"),
            )
        if name == "preview_project":
            return preview_project(
                self.env,
                project_dir=args["project"],
                action=args.get("action", "status"),
                port=args.get("port"),
            )
        if name == "render_video":
            return self.jobs.submit(
                "render",
                args["project"],
                lambda log: render_video(
                    self.env,
                    project_dir=args["project"],
                    log=log,
                    output_path=args.get("output_path"),
                ),
            )
        if name == "publish_draft":
            return publish_draft(
                self.env,
                project_dir=args["project"],
                mp4_path=args.get("mp4_path"),
                webhook_url=args.get("webhook_url"),
            )
        if name == "get_job_status":
            if args.get("job_id"):
                return self.jobs.get(args["job_id"])
            return {"jobs": self.jobs.list_recent(int(args.get("limit", 20)))}
        raise ValueError(f"Unknown tool: {name}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        # Notifications have no id and expect no response
        if msg_id is None:
            return None

        try:
            if method == "initialize":
                req_proto = params.get("protocolVersion", "2024-11-05")
                proto = req_proto if req_proto in SUPPORTED_PROTOCOLS else "2024-11-05"
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": proto,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "video-studio-mcp", "version": __version__},
                    },
                }
            if method == "ping":
                return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
            if method == "tools/call":
                tname = params.get("name", "")
                targs = params.get("arguments") or {}
                try:
                    result = self.dispatch_tool(tname, targs)
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(result, indent=2)}],
                            "isError": False,
                        },
                    }
                except Exception as exc:
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, indent=2)}],
                            "isError": True,
                        },
                    }
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def serve_forever(self) -> None:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError as exc:
                sys.stderr.write(f"[video-studio-mcp] invalid JSON: {exc}\n")
                sys.stderr.flush()
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()


def make_http_server(
    mcp_server: StudioMCPServer,
    host: str,
    port: int,
    token: str | None = None,
    cors_origin: str | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer exposing Streamable HTTP at POST /mcp."""
    expected_token = (token or "").strip()
    allowed_origin = (cors_origin or "").strip()
    verbose = os.environ.get("STUDIO_MCP_VERBOSE", "").strip() == "1"

    class MCPHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send_bytes(self, status: int, body: bytes, content_type: str = "application/json") -> None:
            self.send_response(status)
            if allowed_origin:
                self.send_header("Access-Control-Allow-Origin", allowed_origin)
                self.send_header("Vary", "Origin")
            if body:
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
            else:
                self.send_header("Content-Length", "0")
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _send_json(self, status: int, payload: Any) -> None:
            self._send_bytes(status, json.dumps(payload).encode("utf-8"), "application/json")

        def _check_auth(self) -> bool:
            if not expected_token:
                return True
            auth = self.headers.get("Authorization", "")
            if auth == f"Bearer {expected_token}":
                return True
            self._send_json(
                401,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "Unauthorized"}},
            )
            return False

        def do_OPTIONS(self) -> None:
            path = self.path.split("?", 1)[0]
            if path != "/mcp":
                self._send_json(404, {"error": "Not found"})
                return
            self.send_response(204)
            if allowed_origin:
                self.send_header("Access-Control-Allow-Origin", allowed_origin)
                self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, Mcp-Session-Id")
                self.send_header("Vary", "Origin")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                self._send_json(
                    200,
                    {"ok": True, "server": "video-studio-mcp", "version": __version__},
                )
                return
            if path == "/mcp":
                self._send_json(405, {"error": "Method Not Allowed"})
                return
            self._send_json(404, {"error": "Not found"})

        def do_DELETE(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/mcp":
                self._send_json(405, {"error": "Method Not Allowed"})
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path != "/mcp":
                self._send_json(404, {"error": "Not found"})
                return
            if not self._check_auth():
                return

            raw_len = self.headers.get("Content-Length", "0")
            try:
                content_len = int(raw_len)
            except ValueError:
                self._send_json(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid Content-Length"}},
                )
                return

            body = self.rfile.read(content_len) if content_len > 0 else b""
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                )
                return

            if isinstance(payload, list):
                responses = []
                for item in payload:
                    if not isinstance(item, dict):
                        responses.append(
                            {
                                "jsonrpc": "2.0",
                                "id": None,
                                "error": {"code": -32600, "message": "Invalid Request"},
                            }
                        )
                        continue
                    resp = mcp_server.handle_message(item)
                    if resp is not None:
                        responses.append(resp)
                if not responses:
                    self._send_bytes(202, b"")
                    return
                self._send_json(200, responses)
                return

            if not isinstance(payload, dict):
                self._send_json(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}},
                )
                return

            resp = mcp_server.handle_message(payload)
            if resp is None:
                self._send_bytes(202, b"")
                return
            self._send_json(200, resp)

        def log_message(self, format: str, *args: Any) -> None:
            if verbose:
                sys.stderr.write(f"[video-studio-mcp http] {format % args}\n")
                sys.stderr.flush()

    return ThreadingHTTPServer((host, port), MCPHTTPHandler)


def serve_http(
    server: StudioMCPServer,
    host: str,
    port: int,
    token: str | None = None,
    cors_origin: str | None = None,
) -> None:
    httpd = make_http_server(server, host, port, token=token, cors_origin=cors_origin)
    bound_host, bound_port = httpd.server_address[:2]
    sys.stderr.write(f"[video-studio-mcp] Streamable HTTP listening on http://{bound_host}:{bound_port}/mcp\n")
    sys.stderr.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="video-studio-mcp server (stdio or Streamable HTTP).")
    parser.add_argument("--http", action="store_true", help="Serve Streamable HTTP at POST /mcp instead of stdio.")
    parser.add_argument(
        "--host",
        default=os.environ.get("STUDIO_MCP_HOST", "127.0.0.1"),
        help="Bind host for --http mode (default: 127.0.0.1 or STUDIO_MCP_HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("STUDIO_MCP_PORT", "8765")),
        help="Bind port for --http mode (default: 8765 or STUDIO_MCP_PORT).",
    )
    args = parser.parse_args(argv)
    server = StudioMCPServer()
    if args.http:
        serve_http(
            server,
            host=args.host,
            port=args.port,
            token=os.environ.get("STUDIO_MCP_TOKEN"),
            cors_origin=os.environ.get("STUDIO_MCP_CORS_ORIGIN"),
        )
        return
    server.serve_forever()
