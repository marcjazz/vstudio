"""End-to-end JSON-RPC 2.0 stdio test suite for video-studio-mcp."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from video_studio_mcp.server import StudioMCPServer, make_http_server


class MCPStdioClient:
    def __init__(self, studio_home: Path) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        env["STUDIO_HOME"] = str(studio_home)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "video_studio_mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self._id = 0

    def send(self, method: str, params: dict | None = None, notify: bool = False) -> dict | None:
        msg: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self._id += 1
            msg["id"] = self._id
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        if notify:
            return None
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"MCP server closed stdout unexpectedly. stderr={err}")
        return json.loads(line)

    def call_tool(self, name: str, arguments: dict | None = None) -> tuple[bool, dict]:
        resp = self.send("tools/call", {"name": name, "arguments": arguments or {}})
        assert resp and "result" in resp, f"Bad RPC response: {resp}"
        res = resp["result"]
        payload = json.loads(res["content"][0]["text"])
        return bool(res.get("isError")), payload

    def close(self) -> None:
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        finally:
            if self.proc.stdout and not self.proc.stdout.closed:
                self.proc.stdout.close()
            if self.proc.stderr and not self.proc.stderr.closed:
                self.proc.stderr.close()


class VideoStudioMCPTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vsmcp_test_")
        self.tmp = Path(self._tmp.name)
        self.studio_home = self.tmp / "studio-home"
        self.client = MCPStdioClient(self.studio_home)

    def tearDown(self) -> None:
        self.client.close()
        self._tmp.cleanup()

    def test_full_non_coding_workflow_over_stdio(self) -> None:
        # 1. Initialize handshake & ping
        init = self.client.send("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test"}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(init["result"]["serverInfo"]["name"], "video-studio-mcp")
        self.client.send("notifications/initialized", notify=True)
        self.assertEqual(self.client.send("ping")["result"], {})

        # 2. Verify all 15 tools registered
        tools = self.client.send("tools/list")["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertEqual(len(tools), 15)
        for expected in (
            "check_environment",
            "list_presets",
            "create_preset",
            "list_voices",
            "register_voice",
            "create_project",
            "save_script",
            "build_voiceover",
            "audit_voiceover",
            "extract_sync",
            "run_qa",
            "preview_project",
            "render_video",
            "publish_draft",
            "get_job_status",
        ):
            self.assertIn(expected, names)

        # 3. Environment check
        is_err, env_info = self.client.call_tool("check_environment")
        self.assertFalse(is_err, env_info)
        self.assertTrue(env_info["checks"]["ffmpeg"]["ok"])
        self.assertTrue(env_info["checks"]["ffprobe"]["ok"])
        self.assertTrue(env_info["checks"]["hyperframes"]["ok"])

        # 4. List presets + create custom non-coding preset
        is_err, lp = self.client.call_tool("list_presets")
        self.assertFalse(is_err)
        ids = {p["id"] for p in lp["presets"]}
        self.assertTrue({"authkestra", "authkestra-vault", "editorial-general"}.issubset(ids))

        is_err, cp = self.client.call_tool(
            "create_preset",
            {
                "preset_id": "kdp-habits",
                "name": "Habit Lab Books",
                "cta_command": "Get the workbook linked below",
                "apply_tech_pronunciations": False,
            },
        )
        self.assertFalse(is_err, cp)
        self.assertEqual(cp["id"], "kdp-habits")

        # 5. Register synthetic voice recording processed via real FFmpeg
        raw_wav = self.tmp / "friend-raw.wav"
        subprocess.run(
            [
                env_info["checks"]["ffmpeg"]["path"],
                "-y", "-f", "lavfi",
                "-i", "sine=frequency=160:duration=10",
                "-ar", "48000", "-ac", "1",
                str(raw_wav), "-loglevel", "error",
            ],
            check=True,
        )
        is_err, rv = self.client.call_tool("register_voice", {"name": "Alex Demo", "audio_path": str(raw_wav)})
        self.assertFalse(is_err, rv)
        self.assertEqual(rv["id"], "alex-demo")
        self.assertTrue(Path(rv["primary_ref"]).is_file())
        self.assertEqual(rv["primary_stats"]["selected_duration_sec"], 8.0)

        is_err, lv = self.client.call_tool("list_voices")
        self.assertFalse(is_err)
        self.assertEqual([v["id"] for v in lv["voices"]], ["alex-demo"])

        # 6. Create project using custom non-coding preset + registered voice
        is_err, proj_info = self.client.call_tool(
            "create_project",
            {
                "slug": "tiny-habits-ep1",
                "title": "Why Small Habits Stick",
                "preset": "kdp-habits",
                "format": "16:9",
                "voice": "alex-demo",
            },
        )
        self.assertFalse(is_err, proj_info)
        proj_dir = Path(proj_info["project"])
        self.assertTrue((proj_dir / "index.html").is_file())

        # 7. Save script with firm ending & verify build_voiceover dry_run
        is_err, ss = self.client.call_tool(
            "save_script",
            {
                "project": str(proj_dir),
                "title": "Why Small Habits Stick",
                "acts": [
                    {
                        "id": "act1",
                        "title": "Opening",
                        "scene_id": "s1-hook",
                        "chunks": [{"id": "a1_1", "text": "Most people quit big routines in week two."}],
                    },
                    {
                        "id": "act2",
                        "title": "Takeaway",
                        "scene_id": "s2-close",
                        "chunks": [{"id": "a2_1", "text": "Shrink the habit until skipping feels harder.", "firm_ending": True}],
                    },
                ],
            },
        )
        self.assertFalse(is_err, ss)
        self.assertEqual(ss["acts"], 2)

        is_err, plan = self.client.call_tool("build_voiceover", {"project": str(proj_dir), "dry_run": True})
        self.assertFalse(is_err, plan)
        self.assertEqual(plan["total_chunks"], 2)
        self.assertEqual(plan["to_build"], 2)
        self.assertTrue(plan["voice_conversion_enabled"])
        self.assertFalse(plan["apply_tech_pronunciations"])
        self.assertTrue(plan["chunks"][1]["firm_ending"])

        # 8. Synthetic timings -> extract_sync (skip_whisper=true) -> publish_draft
        (proj_dir / "assets/audio/timings.json").write_text(
            json.dumps(
                [
                    {"id": "a1_1", "act": "act1", "act_title": "Opening", "scene_id": "s1-hook", "start": 0.0, "end": 3.2},
                    {"id": "a2_1", "act": "act2", "act_title": "Takeaway", "scene_id": "s2-close", "start": 3.9, "end": 7.1},
                ]
            ),
            encoding="utf-8",
        )
        is_err, sync = self.client.call_tool("extract_sync", {"project": str(proj_dir), "skip_whisper": True})
        self.assertFalse(is_err, sync)
        self.assertEqual(sync["chapters"][0], "0:00 Opening")
        self.assertEqual(sync["chapters"][1], "0:04 Takeaway")

        is_err, pub = self.client.call_tool("publish_draft", {"project": str(proj_dir)})
        self.assertFalse(is_err, pub)
        self.assertIn("0:04 Takeaway", Path(pub["publish_md"]).read_text(encoding="utf-8"))

        # 9. Run real hyperframes check --json via run_qa tool!
        is_err, qa = self.client.call_tool("run_qa", {"project": str(proj_dir)})
        self.assertFalse(is_err, qa)
        self.assertTrue(qa["ok"], qa)
        self.assertEqual(qa["errors"], 0, qa)
        self.assertEqual(qa["warnings"], 0, qa)

        # 10. Verify get_job_status works cleanly when listing recent jobs
        is_err, js = self.client.call_tool("get_job_status")
        self.assertFalse(is_err, js)
        self.assertIn("jobs", js)

    def test_streamable_http_transport(self) -> None:
        prev_home = os.environ.get("STUDIO_HOME")
        os.environ["STUDIO_HOME"] = str(self.studio_home)
        token = "secret-test-token"
        httpd = make_http_server(StudioMCPServer(), "127.0.0.1", 0, token=token)
        host, port = httpd.server_address[:2]
        base_url = f"http://{host}:{port}"
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def post_mcp(payload: dict, auth_token: str | None = token) -> tuple[int, dict | None]:
            headers = {"Content-Type": "application/json"}
            if auth_token is not None:
                headers["Authorization"] = f"Bearer {auth_token}"
            req = urllib.request.Request(
                f"{base_url}/mcp",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with opener.open(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, (json.loads(raw) if raw else None)

        try:
            # 1. Health check endpoint
            with opener.open(f"{base_url}/healthz", timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(health["ok"])
                self.assertEqual(health["server"], "video-studio-mcp")

            # 2. Missing bearer token -> 401
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                post_mcp({"jsonrpc": "2.0", "id": 1, "method": "ping"}, auth_token=None)
            self.assertEqual(ctx.exception.code, 401)
            ctx.exception.close()

            # 3. Initialize -> 200
            status, init = post_mcp(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "http-test"}},
                }
            )
            self.assertEqual(status, 200)
            self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")

            # 4. Notification (no id) -> 202 Accepted
            status, body = post_mcp({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.assertEqual(status, 202)
            self.assertIsNone(body)

            # 5. List tools -> 15 tools
            status, tools_resp = post_mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self.assertEqual(status, 200)
            self.assertEqual(len(tools_resp["result"]["tools"]), 15)

            # 6. Call list_presets -> bundled presets visible
            status, call_resp = post_mcp(
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_presets", "arguments": {}}}
            )
            self.assertEqual(status, 200)
            self.assertFalse(call_resp["result"]["isError"])
            presets_payload = json.loads(call_resp["result"]["content"][0]["text"])
            ids = {p["id"] for p in presets_payload["presets"]}
            self.assertTrue({"authkestra", "authkestra-vault", "editorial-general"}.issubset(ids))
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
            if prev_home is None:
                os.environ.pop("STUDIO_HOME", None)
            else:
                os.environ["STUDIO_HOME"] = prev_home


if __name__ == "__main__":
    unittest.main()
