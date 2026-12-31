# Publishing & Marketplace Checklist

Release checklist for shipping `vstudio` across GitHub, GHCR, PyPI, Antigravity Agent Marketplace, the Official MCP Registry, Claude Code Marketplace, and `skills.sh`.

## 1. Automated tag release (GHCR + Official MCP Registry)

Pushing a `v*` tag triggers three jobs in `.github/workflows/ci.yml`:

1. `test`: compiles Python, validates all JSON manifests, builds and tests the wheel presets, and runs the stdio and Streamable HTTP tests.
2. `docker`: builds and pushes `ghcr.io/marcjazz/vstudio:<version>`, `:<major>.<minor>`, and `:latest` with the `io.modelcontextprotocol.server.name=io.github.marcjazz/vstudio` OCI label.
3. `publish-mcp`: syncs `server.json` to the tag version, validates it, logs into the Official MCP Registry via GitHub Actions OIDC (`github-oidc`), and publishes `io.github.marcjazz/vstudio`.

```bash
git tag v0.2.0
git push origin v0.2.0
```

## 2. Manual Docker build and push

Requires a running Docker daemon:

```bash
docker build -t ghcr.io/marcjazz/vstudio:0.2.0 -t ghcr.io/marcjazz/vstudio:latest .
docker push ghcr.io/marcjazz/vstudio:0.2.0
docker push ghcr.io/marcjazz/vstudio:latest
```

## 3. Optional: Publish Python package to PyPI

`server.json` currently publishes the verified public GHCR OCI image (`ghcr.io/marcjazz/vstudio`). `README.md` already includes the `mcp-name: io.github.marcjazz/vstudio` verification marker, so once you publish `vstudio` to PyPI you can add the `pypi` package entry back to `server.json`:

```bash
uv build
uv publish
```

```json
{
  "registryType": "pypi",
  "identifier": "vstudio",
  "version": "0.2.0",
  "runtimeHint": "uvx",
  "transport": { "type": "stdio" }
}
```

## 4. Antigravity Agent Marketplace

1. Confirm zero errors and zero warnings locally:
   ```bash
   agy plugin validate --strict ./plugin
   ```
2. Push the validated repo to `https://github.com/marcjazz/vstudio`.
3. Submit `https://github.com/marcjazz/vstudio` (`plugin/`) through the Antigravity Marketplace creator form linked from `https://antigravity.google`.
4. After approval, users install it from **Plugins > Marketplace** or via:
   ```bash
   agy plugin install vstudio
   ```

## 5. Manual Official MCP Registry publish

If you ever need to publish `server.json` manually outside GitHub Actions:

```bash
mcp-publisher login github
mcp-publisher validate server.json
mcp-publisher publish
```

## 6. Claude Code Marketplace & `skills.sh`

Claude Code users can register this repo directly from GitHub:

```text
/plugin marketplace add marcjazz/vstudio
/plugin install vstudio
```

Skills under `plugin/skills/` can also be installed standalone in compatible agents via:

```bash
npx skills add marcjazz/vstudio
```
