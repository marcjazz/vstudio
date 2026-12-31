# Publishing & Marketplace Checklist

Release checklist for shipping `video-studio-mcp` across GitHub, GHCR, PyPI, Antigravity Agent Marketplace, the Official MCP Registry, Claude Code Marketplace, and `skills.sh`.

## 1. Push the standalone Git repository

Create `https://github.com/Authkestra/video-studio-mcp` (public if you want unauthenticated `uvx`, Marketplace review, and registry checks), then push:

```bash
git remote add origin https://github.com/Authkestra/video-studio-mcp.git
git push -u origin main
```

If you host the repo under a different GitHub owner or name, update the URLs in `pyproject.toml`, `server.json`, `plugin/plugin.json`, `plugin/mcp_config.json`, `.mcp.json`, `.claude-plugin/plugin.json`, `configs/mcp-docker-stdio.json`, `docker-compose.yml`, and `.github/workflows/ci.yml`.

## 2. Publish Docker image to GHCR

Tagging a release triggers the `docker` job in `.github/workflows/ci.yml`, which builds and pushes `ghcr.io/authkestra/video-studio-mcp:<version>` and `:latest`:

```bash
git tag v0.1.0
git push origin v0.1.0
```

Manual local build and push (requires a running Docker daemon):

```bash
docker build -t ghcr.io/authkestra/video-studio-mcp:0.1.0 -t ghcr.io/authkestra/video-studio-mcp:latest .
docker push ghcr.io/authkestra/video-studio-mcp:0.1.0
docker push ghcr.io/authkestra/video-studio-mcp:latest
```

## 3. Publish Python package to PyPI

`README.md` already includes the `mcp-name: io.github.authkestra/video-studio-mcp` verification marker required by the Official MCP Registry.

```bash
python3 -m pip install --upgrade build twine
python3 -m build
python3 -m twine check dist/*
python3 -m twine upload dist/*
```

Or with `uv`:

```bash
uv build
uv publish
```

## 4. Antigravity Agent Marketplace

1. Confirm zero errors and zero warnings locally:
   ```bash
   agy plugin validate --strict ./plugin
   ```
2. Push the validated repo to GitHub.
3. Submit the repository URL (`https://github.com/Authkestra/video-studio-mcp`) and `plugin/` path through the Antigravity Marketplace creator form linked from `https://antigravity.google`.
4. After approval, users install it from **Plugins > Marketplace** or via:
   ```bash
   agy plugin install video-studio
   ```

## 5. Official MCP Registry (`server.json`)

After pushing the PyPI package and GHCR image for `0.1.0`:

```bash
mcp-publisher login github
mcp-publisher validate server.json
mcp-publisher publish
```

The `name` (`io.github.authkestra/video-studio-mcp`) matches the `Authkestra` GitHub namespace and the `mcp-name` marker in `README.md`.

## 6. Claude Code Marketplace & `skills.sh`

Claude Code users can register this repo directly once pushed to GitHub:

```text
/plugin marketplace add Authkestra/video-studio-mcp
/plugin install video-studio
```

Skills under `plugin/skills/` can also be installed standalone in compatible agents via:

```bash
npx skills add Authkestra/video-studio-mcp
```
