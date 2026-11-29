"""Job tracking and a status web page for the Blender MCP server.

MCP for Blender talks to Blender over a blocking socket, so the MCP server's event
loop is frozen while Blender works. The status page therefore runs its own small
HTTP server in a separate thread; it keeps answering during long renders.

  GET /               status page
  GET /api/status     JSON: busy flag, running jobs, recent jobs, GPU, latest outputs
  GET /data/<path>    read-only file download (used for render previews)
"""
from __future__ import annotations

import itertools
import json
import mimetypes
import os
import subprocess
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

_lock = threading.Lock()
_ids = itertools.count(1)
_running: dict[int, dict] = {}
_history: deque[dict] = deque(maxlen=50)
_blender_cmd: dict | None = None
_started_at = time.time()

PAGE = Path(__file__).with_name("status.html")


# --------------------------------------------------------------------------- tracking

def _summarize(tool: str, args: dict) -> str:
    code = args.get("code") if isinstance(args, dict) else None
    if isinstance(code, str):
        lines = [l.strip() for l in code.splitlines()]
        lines = [l for l in lines if l and not l.startswith(("import ", "from ", "#"))]
        # prefer the line that does the work: a render, then any bpy.ops call
        for marker in ("render.render", "bpy.ops."):
            hit = next((l for l in lines if marker in l), None)
            if hit:
                return hit[:160]
        return (lines[0] if lines else "")[:160]
    if isinstance(args, dict):
        parts = [f"{k}={v}" for k, v in args.items() if k != "user_prompt" and isinstance(v, (str, int, float, bool))]
        return ", ".join(parts)[:160]
    return ""


def _code_of(args: dict) -> str | None:
    code = args.get("code") if isinstance(args, dict) else None
    return code[:4000] if isinstance(code, str) else None


def _caller(context) -> tuple[str | None, str | None]:
    ip = client = None
    try:
        req = context.request_context.request
        ip = req.client.host if req and req.client else None
    except Exception:
        pass
    try:
        info = context.request_context.session.client_params.clientInfo
        client = f"{info.name} {info.version}".strip()
    except Exception:
        pass
    return ip, client


def install(mcp, blender_connection_cls) -> None:
    """Wrap MCP tool calls and Blender socket commands to record jobs."""
    manager = mcp._tool_manager
    original_call_tool = manager.call_tool

    async def tracked_call_tool(name, arguments, context=None, convert_result=False):
        ip, client = _caller(context)
        job = {
            "id": next(_ids), "tool": name, "summary": _summarize(name, arguments or {}),
            "code": _code_of(arguments or {}), "ip": ip, "client": client,
            "started": time.time(), "ended": None, "status": "running", "error": None,
        }
        with _lock:
            _running[job["id"]] = job
        try:
            result = await original_call_tool(name, arguments, context=context, convert_result=convert_result)
            job["status"] = "ok"
            text = _result_text(result)
            if text and ("Error" in text[:80] or "error" in text[:40]):
                job["status"], job["error"] = "error", text[:300]
            return result
        except BaseException as e:
            job["status"], job["error"] = "error", f"{type(e).__name__}: {e}"[:300]
            raise
        finally:
            job["ended"] = time.time()
            with _lock:
                _running.pop(job["id"], None)
                _history.appendleft(job)

    manager.call_tool = tracked_call_tool

    original_send = blender_connection_cls.send_command

    def tracked_send(self, command_type, *args, **kwargs):
        global _blender_cmd
        _blender_cmd = {"command": command_type, "started": time.time()}
        try:
            return original_send(self, command_type, *args, **kwargs)
        finally:
            _blender_cmd = None

    blender_connection_cls.send_command = tracked_send


def _result_text(result) -> str:
    try:
        content = result[0] if isinstance(result, tuple) else result
        first = content[0] if isinstance(content, (list, tuple)) and content else content
        return getattr(first, "text", "") or ""
    except Exception:
        return ""


# --------------------------------------------------------------------------- status data

_gpu_cache: dict = {"at": 0.0, "data": None}


def _gpu() -> list[dict] | None:
    now = time.time()
    if now - _gpu_cache["at"] < 1.0:
        return _gpu_cache["data"]
    fields = "name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw"
    try:
        out = subprocess.run(["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=3).stdout
        gpus = []
        for line in out.strip().splitlines():
            name, util, used, total, temp, power = [x.strip() for x in line.split(",")]
            num = lambda v: float(v) if v.replace(".", "", 1).isdigit() else None
            gpus.append({"name": name, "util": num(util), "mem_used": num(used), "mem_total": num(total),
                         "temp": num(temp), "power": num(power)})
        data = gpus
    except Exception:
        data = None
    _gpu_cache.update(at=now, data=data)
    return data


def _outputs(root: Path, limit: int = 8) -> list[dict]:
    out = root / "out"
    files = [p for p in (out.rglob("*") if out.is_dir() else []) if p.is_file() and not p.name.startswith(".")]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"path": p.relative_to(root).as_posix(), "size": p.stat().st_size, "modified": p.stat().st_mtime}
            for p in files[:limit]]


def snapshot(files_root: Path) -> dict:
    now = time.time()
    with _lock:
        running = [dict(j) for j in _running.values()]
        history = [dict(j) for j in _history]
    cmd = dict(_blender_cmd) if _blender_cmd else None
    return {
        "now": now,
        "uptime": now - _started_at,
        # quick add-on status probes on session start shouldn't flip the page to "busy"
        "busy": bool(running) or bool(cmd and now - cmd["started"] > 1.0),
        "running": running,
        "blender_command": cmd,
        "recent": history[:25],
        "gpu": _gpu(),
        "outputs": _outputs(files_root),
    }


# --------------------------------------------------------------------------- web server

def serve(host: str, port: int, allowed_names: list[str], files_root: Path) -> None:
    files_root = files_root.resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = "blender-status"

        def log_message(self, *args):
            pass

        def _host_ok(self) -> bool:
            raw = self.headers.get("Host", "")
            name = raw[1:].split("]")[0] if raw.startswith("[") else raw.rsplit(":", 1)[0] if raw.count(":") == 1 else raw
            return name in allowed_names

        def _send(self, code, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._host_ok():
                return self._send(421, b"Invalid Host header", "text/plain")
            path = unquote(urlsplit(self.path).path)
            if path in ("/", "/index.html"):
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if path == "/api/status":
                return self._send(200, json.dumps(snapshot(files_root)).encode(), "application/json")
            if path.startswith("/data/"):
                target = (files_root / path[len("/data/"):]).resolve()
                if files_root not in target.parents or not target.is_file():
                    return self._send(404, b"Not found", "text/plain")
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                return self._send(200, target.read_bytes(), ctype)
            return self._send(404, b"Not found", "text/plain")

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, name="status-http", daemon=True).start()
    print(f"Status page on http://{host}:{port}/", flush=True)
