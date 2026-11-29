"""Serve MCP for Blender over streamable HTTP inside the container, plus a file endpoint.

  POST/GET  /mcp            MCP (streamable HTTP)
  GET       /files/         JSON list of everything under /data
  GET       /files/<path>   download a file
  PUT       /files/<path>   upload a file (creates folders), e.g. curl -T model.blend .../files/in/model.blend
  DELETE    /files/<path>   delete a file

The status page (is a job running? GPU load, recent jobs) runs on STATUS_HTTP_PORT
(default 8766) in its own thread, see status.py.

Env:
  MCP_HTTP_HOST      listen address (default 0.0.0.0; the firewall only lets tailscale0 in)
  MCP_HTTP_PORT      listen port (default 8765)
  MCP_ALLOWED_HOSTS  comma-separated Host header names to accept, any port
  FILES_ROOT         folder served under /files/ (default /data)
"""
import json
import os
import tempfile
from pathlib import Path

os.environ.setdefault("BLENDER_MCP_DISABLE_TELEMETRY", "1")

from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response

from blender_mcp import context_log
from blender_mcp.server import SERVER_INSTRUCTIONS, BlenderConnection, mcp

import status

host = os.environ.get("MCP_HTTP_HOST", "0.0.0.0")
port = int(os.environ.get("MCP_HTTP_PORT", "8765"))
names = [n.strip() for n in os.environ.get("MCP_ALLOWED_HOSTS", "localhost").split(",") if n.strip()]
files_root = Path(os.environ.get("FILES_ROOT", "/data")).resolve()

mcp.settings.host = host
mcp.settings.port = port
mcp.settings.streamable_http_path = "/mcp"
mcp.settings.transport_security = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=[h for n in names for h in (n, f"{n}:*")],
    allowed_origins=[f"https://{n}" for n in names] + [f"http://{n}:{port}" for n in names],
)


def _host_ok(request: Request) -> bool:
    raw = request.headers.get("host", "")
    name = raw[1:].split("]")[0] if raw.startswith("[") else raw.rsplit(":", 1)[0] if raw.count(":") == 1 else raw
    return name in names


def _resolve(rel: str) -> Path | None:
    target = (files_root / rel).resolve()
    if target != files_root and files_root not in target.parents:
        return None
    return target


@mcp.custom_route("/files/", methods=["GET"])
async def list_files(request: Request) -> Response:
    if not _host_ok(request):
        return PlainTextResponse("Invalid Host header", status_code=421)
    entries = [
        {"path": p.relative_to(files_root).as_posix(), "size": p.stat().st_size, "modified": int(p.stat().st_mtime)}
        for p in sorted(files_root.rglob("*")) if p.is_file()
    ]
    return JSONResponse(entries)


@mcp.custom_route("/files/{path:path}", methods=["GET", "PUT", "DELETE"])
async def file_item(request: Request) -> Response:
    if not _host_ok(request):
        return PlainTextResponse("Invalid Host header", status_code=421)
    target = _resolve(request.path_params["path"])
    if target is None or target == files_root:
        return PlainTextResponse("Bad path", status_code=400)

    if request.method == "GET":
        if not target.is_file():
            return PlainTextResponse("Not found", status_code=404)
        return FileResponse(target, filename=target.name)

    if request.method == "DELETE":
        if not target.is_file():
            return PlainTextResponse("Not found", status_code=404)
        target.unlink()
        return Response(status_code=204)

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".upload-")
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            async for chunk in request.stream():
                out.write(chunk)
                size += len(chunk)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return Response(json.dumps({"path": target.relative_to(files_root).as_posix(), "size": size}),
                    status_code=201, media_type="application/json")


status.install(mcp, BlenderConnection)
status.serve(host, int(os.environ.get("STATUS_HTTP_PORT", "8766")), names, files_root)

context_log.install(mcp, SERVER_INSTRUCTIONS)
mcp.run(transport="streamable-http")
