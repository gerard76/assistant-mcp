"""Gerard's assistant MCP server.

Gives Claude a shell on this machine: run commands, read/write files and run
long jobs in the background. Login via GitHub OAuth, restricted to one GitHub
account (ALLOWED_GITHUB_LOGIN).
"""

from __future__ import annotations

import os
import secrets
import signal
import subprocess
import time
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.server.auth.providers.github import GitHubProvider

# ---------------------------------------------------------------- config

BASE_URL = os.environ["BASE_URL"].rstrip("/")
ALLOWED_LOGIN = os.environ["ALLOWED_GITHUB_LOGIN"].strip().lower()
WORKDIR = Path(os.environ.get("WORKDIR", str(Path.home()))).expanduser()
JOBS_DIR = WORKDIR / ".jobs"
PORT = int(os.environ.get("PORT", "8000"))
MAX_OUTPUT = 60_000  # characters returned per stream

# Secrets of the server itself never reach commands Claude runs.
_SERVER_SECRETS = {"GITHUB_CLIENT_SECRET", "JWT_SIGNING_KEY", "GITHUB_CLIENT_ID"}


def _child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _SERVER_SECRETS}
    env.setdefault("HOME", str(Path.home()))
    return env


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    return f"[... {len(text) - MAX_OUTPUT} chars cut, showing the end ...]\n" + text[-MAX_OUTPUT:]


# ---------------------------------------------------------------- auth


class _OnlyOneUser:
    """Wraps the GitHub token verifier: only ALLOWED_GITHUB_LOGIN gets in."""

    def __init__(self, inner):
        self._inner = inner
        self.required_scopes = inner.required_scopes

    async def verify_token(self, token: str):
        result = await self._inner.verify_token(token)
        if result is None:
            return None
        login = str((result.claims or {}).get("login") or "").lower()
        return result if login == ALLOWED_LOGIN else None

    def __getattr__(self, name):
        return getattr(self._inner, name)


auth = GitHubProvider(
    client_id=os.environ["GITHUB_CLIENT_ID"],
    client_secret=os.environ["GITHUB_CLIENT_SECRET"],
    base_url=BASE_URL,
    jwt_signing_key=os.environ["JWT_SIGNING_KEY"],
)
auth._token_validator = _OnlyOneUser(auth._token_validator)

# ---------------------------------------------------------------- server

INSTRUCTIONS = f"""\
This is Gerard's own always-on server (Linux). You have a full shell here.
- Working directory: {WORKDIR}. Keep scripts and notes in {WORKDIR}/scripts and {WORKDIR}/notes.
- Home Assistant: REST/WebSocket API at $HA_URL with admin token $HA_TOKEN
  (e.g. curl -s -H "Authorization: Bearer $HA_TOKEN" $HA_URL/api/states).
  The HA host is also reachable over Tailscale.
- Ruby, Python and the usual tools are installed; install what you need (sudo works).
- Use `run` for anything that finishes within ~10 minutes; use `job_start` +
  `job_status` for longer computations (backtests etc.).
- Before destructive or irreversible actions (deleting data, changing HA config,
  anything involving money), say what you will do and wait for Gerard's OK.
"""

mcp = FastMCP("Gerard's assistant", instructions=INSTRUCTIONS, auth=auth)


@mcp.tool
def run(command: str, cwd: str | None = None, timeout_s: int = 120) -> dict:
    """Run a bash command on the server and return exit code, stdout and stderr.

    timeout_s: max 600. For longer work use job_start.
    """
    timeout_s = max(1, min(int(timeout_s), 600))
    try:
        p = subprocess.run(
            ["bash", "-lc", command],
            cwd=str(Path(cwd).expanduser()) if cwd else str(WORKDIR),
            env=_child_env(),
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        return {"exit_code": p.returncode, "stdout": _clip(p.stdout), "stderr": _clip(p.stderr)}
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or "")
        return {
            "exit_code": None,
            "timed_out": True,
            "stdout": _clip(out),
            "stderr": _clip(err) + f"\n[timed out after {timeout_s}s; use job_start for long work]",
        }


@mcp.tool
def read_file(path: str, offset: int = 0, limit: int = 2000) -> str:
    """Read a text file. offset/limit are line numbers (0-based offset)."""
    lines = Path(path).expanduser().read_text(errors="replace").splitlines()
    chunk = lines[offset : offset + limit]
    more = len(lines) - (offset + len(chunk))
    text = "\n".join(chunk)
    if more > 0:
        text += f"\n[... {more} more lines; read again with offset={offset + len(chunk)}]"
    return _clip(text)


@mcp.tool
def write_file(path: str, content: str, append: bool = False) -> str:
    """Write (or append to) a text file. Parent folders are created."""
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a" if append else "w") as f:
        f.write(content)
    return f"wrote {len(content)} chars to {p}"


# ---------------------------------------------------------------- jobs


def _job_paths(job_id: str) -> tuple[Path, Path, Path, Path]:
    d = JOBS_DIR / job_id
    return d, d / "command", d / "output.log", d / "exit_code"


@mcp.tool
def job_start(command: str, cwd: str | None = None) -> dict:
    """Start a long-running bash command in the background. Returns a job id.

    The job survives this conversation; check it later with job_status.
    """
    job_id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    d, cmd_file, log, code = _job_paths(job_id)
    d.mkdir(parents=True)
    cmd_file.write_text(command)
    wrapped = f"( {command} ) > {log} 2>&1; echo $? > {code}"
    p = subprocess.Popen(
        ["bash", "-lc", wrapped],
        cwd=str(Path(cwd).expanduser()) if cwd else str(WORKDIR),
        env=_child_env(),
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    (d / "pid").write_text(str(p.pid))
    return {"job_id": job_id, "pid": p.pid}


@mcp.tool
def job_status(job_id: str, tail_lines: int = 50) -> dict:
    """Status and the last lines of output of a background job."""
    d, cmd_file, log, code = _job_paths(job_id)
    if not d.exists():
        return {"error": f"unknown job {job_id}"}
    lines = log.read_text(errors="replace").splitlines() if log.exists() else []
    return {
        "job_id": job_id,
        "command": cmd_file.read_text(),
        "running": not code.exists(),
        "exit_code": int(code.read_text().strip()) if code.exists() else None,
        "output_tail": _clip("\n".join(lines[-max(1, tail_lines):])),
        "log_file": str(log),
    }


@mcp.tool
def job_list(limit: int = 20) -> list[dict]:
    """The most recent background jobs."""
    if not JOBS_DIR.exists():
        return []
    out = []
    for d in sorted(JOBS_DIR.iterdir(), reverse=True)[:limit]:
        code = d / "exit_code"
        out.append(
            {
                "job_id": d.name,
                "command": (d / "command").read_text()[:200],
                "running": not code.exists(),
                "exit_code": int(code.read_text().strip()) if code.exists() else None,
            }
        )
    return out


@mcp.tool
def job_kill(job_id: str) -> str:
    """Stop a running background job."""
    d, *_ = _job_paths(job_id)
    pid_file = d / "pid"
    if not pid_file.exists():
        return f"unknown job {job_id}"
    try:
        os.killpg(int(pid_file.read_text()), signal.SIGTERM)
        return f"sent SIGTERM to job {job_id}"
    except ProcessLookupError:
        return f"job {job_id} was not running"


if __name__ == "__main__":
    WORKDIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    mcp.run(transport="http", host="127.0.0.1", port=PORT)
