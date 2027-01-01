# Pairtab

A self-hosted pool of real, headful Chrome browsers that people and AI agents can share.
Each browser runs in its own Docker container with a virtual display, so you can watch
and take over any of them live over noVNC, and record their network traffic.

- **Dashboard** (`:9001`): the browser pool, named profiles, live view, network recorder and recordings.
- **HTTP API** (`:9100`): rent and release browsers, drive them, record and search traffic. Every route is documented at http://127.0.0.1:9100/docs.
- **MCP server** (`mcp/`): lets an agent such as Claude Code browse with a persistent profile and search what it recorded.

## Quick start

Requirements: Docker with Compose v2, `curl`, and about 4 GB of RAM per browser. Linux
(x86-64) is the main platform; arm64 Linux needs amd64 emulation
(`docker run --privileged --rm tonistiigi/binfmt --install amd64`). macOS needs Docker Desktop 4.34+ with host networking
turned on, and runs the amd64 browser image under Rosetta.

```bash
cp .env.example .env      # optional
./build_and_run.sh        # builds the images, starts the stack, installs the MCP
```

Then open http://127.0.0.1:9001. `--no-mcp` skips the MCP install and `--no-build`
restarts without rebuilding. `make logs` follows the orchestrator log and
`docker compose down` stops everything.

## Configuration

Settings come from `config.yaml` (copied from `config.example.yaml` on first run) and
from environment variables, which win. `.env.example` lists the ones compose forwards.

| `config.yaml` | Environment | Default | Meaning |
|---|---|---|---|
| `host` | `PAIRTAB_HOST` | `127.0.0.1` | API bind address |
| `port` | `PAIRTAB_PORT` | 9100 | API port |
| | `PAIRTAB_API_TOKEN` | empty | Token every client must send (see Security) |
| `dashboard_origin` | `PAIRTAB_DASHBOARD_ORIGIN` | `http://127.0.0.1:9001` | CORS origin |
| | `PAIRTAB_DASHBOARD_LISTEN` | `127.0.0.1:9001` | Dashboard listen address |
| `pool.idle_seconds` | `PAIRTAB_POOL_IDLE_SECONDS` | 300 | Stop idle released browsers (0 disables) |
| `pool.agent_idle_seconds` | `PAIRTAB_POOL_AGENT_IDLE_SECONDS` | 30 | Same, for agent profiles |
| `pool.per_browser.{mem_gb,cpu_count,pids_limit}` | | 4 / 2 / 2048 | Docker limits per browser |
| `default_proxy` | `PAIRTAB_DEFAULT_PROXY` | none | `http://` or `socks5://` proxy for new browsers |
| `captcha` | `CAPSOLVER_API_KEY` | empty | Optional captcha solving via CapSolver (paid) |
| | `PAIRTAB_ACCESS_TEAM_DOMAIN`, `PAIRTAB_ACCESS_AUD` | empty | Cloudflare Access |

## MCP

`./mcp/install.sh` registers the `pairtab` MCP server in Claude Code and links
`mcp/SKILL.md` as the `pairtab` skill. For another host:
`./mcp/install.sh --url http://<host>:9100 --token <token>`. Restart Claude Code afterwards.

## Security

Everything listens on 127.0.0.1, so only this machine can reach Pairtab. To expose it, set
`PAIRTAB_API_TOKEN` (`openssl rand -hex 32`): clients then send it as an `X-Pairtab-Token`
header, or `?token=` (open the dashboard once as `http://<host>:9001/?token=<token>`).
The API refuses to start on a non-loopback address without a token or Cloudflare Access.

Run Pairtab on a machine dedicated to it: the orchestrator mounts the Docker socket (root on
the host), and profiles and recordings hold cookies and full traffic, unencrypted.

## Development

Tools and tests run in Docker; the dashboard needs Node.js 22.

```bash
make check            # ruff, format, ty, dashboard typecheck
make test             # Python and dashboard tests
make python/format    # apply ruff fixes and formatting
make python/test/e2e  # smoke test against the running stack
./tests/run_e2e.sh    # same smoke test; checks /ready first
```

The live smoke test is one named flow in `tests/test_e2e.py`: open a session, close it, open it again, visit a local fixture and example.com, then click, type, fill, press keys, drag a slider, scroll, hover, use a native `<select>`, screenshot, and check that a 404 is reported as missing and that `look` matches the page that session opened. A failure prints the step name and the raw tool reply.

## License

[MIT](LICENSE)
