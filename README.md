# assistant-mcp

A small MCP server that gives Claude a shell on Gerard's always-on server:
run commands, read/write files, and run long jobs in the background.
Claude writes the tools it needs on the spot, so nothing has to be built in advance.

- Login: GitHub OAuth, **only** the account in `ALLOWED_GITHUB_LOGIN` gets in.
- Public HTTPS via Tailscale Funnel; nothing else on the server is exposed.
- Home Assistant is reached over Tailscale with an admin token (`HA_URL`, `HA_TOKEN`).
- Secrets live in `/etc/assistant-mcp.env` (root-only), never in this repo.
  The server's own OAuth secrets are stripped from the environment of every command.

## Install / update (on the server, as root)

```bash
curl -fsSL https://raw.githubusercontent.com/gerard76/assistant-mcp/main/install.sh | bash
```

The script prints the GitHub OAuth App values and the MCP URL at the end.

## Tools

| Tool | What it does |
|---|---|
| `run` | Run a bash command (max 10 min) |
| `read_file` / `write_file` | Read or write text files |
| `job_start` / `job_status` / `job_list` / `job_kill` | Background jobs that outlive the conversation |

## Logs

```bash
journalctl -u assistant-mcp -f
```
