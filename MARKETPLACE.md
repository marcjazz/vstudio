# Publishing & Marketplace Checklist

Release checklist for shipping `vstudio` across GitHub, TestPyPI, PyPI, GHCR, Antigravity Agent Marketplace, the Official MCP Registry, Claude Code Marketplace, and `skills.sh`.

## 1. Automated release (`release-please`)

`release-plz` is Rust-only, so `vstudio` uses `release-please` (`.github/workflows/release.yml`), which gives the same release-PR workflow for Python:

1. Merge Conventional Commits (`feat:`, `fix:`, `refactor:`) into `main`.
2. `release-please` opens or updates a `chore(main): release X.Y.Z` pull request that bumps `pyproject.toml`, `src/vstudio/__init__.py`, `server.json`, `plugin/plugin.json`, `.claude-plugin/plugin.json`, and `CHANGELOG.md`.
3. Merging that pull request creates the `vX.Y.Z` tag and GitHub release, then runs the publish jobs in the same workflow:
   - `build`: builds the sdist and wheel with `uv build`.
   - `testpypi`: publishes to TestPyPI via Trusted Publishing (`testpypi` environment).
   - `pypi`: publishes to PyPI via Trusted Publishing (`pypi` environment).
   - `docker`: builds and pushes `ghcr.io/marcjazz/vstudio:<version>`, `:<major>.<minor>`, and `:latest` with `io.modelcontextprotocol.server.name=io.github.marcjazz/vstudio`.
   - `publish-mcp`: syncs `server.json`, validates it, logs into the Official MCP Registry via GitHub Actions OIDC (`github-oidc`), and publishes `io.github.marcjazz/vstudio`.

### One-time Trusted Publishing setup

Before merging the first release PR, register pending publishers on both PyPI instances matching `.github/workflows/release.yml`:

- **PyPI (`https://pypi.org/manage/account/publishing/`):** owner `marcjazz`, repository `vstudio`, workflow `release.yml`, environment `pypi`.
- **TestPyPI (`https://test.pypi.org/manage/account/publishing/`):** owner `marcjazz`, repository `vstudio`, workflow `release.yml`, environment `testpypi`.

## 2. Manual Docker build and push

Requires a running Docker daemon:

```bash
docker build -t ghcr.io/marcjazz/vstudio:0.2.0 -t ghcr.io/marcjazz/vstudio:latest .
docker push ghcr.io/marcjazz/vstudio:0.2.0
docker push ghcr.io/marcjazz/vstudio:latest
```

## 3. PyPI and `server.json`

`server.json` lists both the `pypi` package (`vstudio`) and the `oci` image (`ghcr.io/marcjazz/vstudio`). `README.md` includes the `mcp-name: io.github.marcjazz/vstudio` verification marker required by the Official MCP Registry.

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
