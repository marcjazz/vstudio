# Video Studio Antigravity Plugin

Bundles the `studio` MCP server (powered by `video-studio-mcp`) with two skills (`video-studio` and `niche-template`) so creators can run the full HyperFrames pipeline in chat without touching Python scripts, FFmpeg commands, or JSON.

## Default install (`uvx`)

By default, `mcp_config.json` launches the server with `uvx` directly from GitHub:

```json
{
  "mcpServers": {
    "studio": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/Authkestra/video-studio-mcp",
        "video-studio-mcp"
      ]
    }
  }
}
```

## Local dev or Docker overrides

If you are developing locally or prefer Docker instead of `uvx`, copy one of the snippets from `../configs/` into your installed `mcp_config.json`:

- `../configs/mcp-local-dev.json`: run from an editable install (`pip install -e .`).
- `../configs/mcp-docker-stdio.json`: run in Docker over stdio with a persistent `/studio` volume.
- `../configs/mcp-docker-http.json`: connect to a running `video-studio-mcp --http` container at `http://127.0.0.1:8765/mcp`.

To install locally in Antigravity:

```bash
agy plugin validate --strict ./plugin
agy plugin install ./plugin
```

## Optional Activepieces automation

Pass `webhook_url` to `publish_draft` pointing at a self-hosted Activepieces Catch Webhook URL whenever you want automated archiving or notifications after export. The plugin works completely standalone without Docker.
