#!/usr/bin/env bash
# Start Xvfb, Blender (UI on the virtual display) and the HTTP MCP server.
# If either Blender or the MCP server exits, stop the other so Docker restarts the container.
set -euo pipefail

export DISPLAY=:99
# Docker keeps the container's filesystem across restarts (e.g. after a host reboot),
# so a lock and socket from the previous run can still be here. Xvfb then refuses to
# start ("Server is already active for display 99") and Blender finds no display.
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
Xvfb :99 -screen 0 "${XVFB_RESOLUTION:-1920x1080x24}" -nolisten tcp &
XVFB_PID=$!
for _ in $(seq 100); do
    [ -S /tmp/.X11-unix/X99 ] && break
    kill -0 "$XVFB_PID" 2>/dev/null || { echo "entrypoint: Xvfb failed to start" >&2; exit 1; }
    sleep 0.1
done
[ -S /tmp/.X11-unix/X99 ] || { echo "entrypoint: Xvfb not ready after 10s" >&2; exit 1; }

if [ -n "${BLEND_FILE:-}" ] && [ -f "$BLEND_FILE" ]; then
    /opt/blender/blender "$BLEND_FILE" &
else
    /opt/blender/blender &
fi
BLENDER_PID=$!

/opt/mcp/bin/python /opt/mcp-http/serve_http.py &
MCP_PID=$!

trap 'kill "$BLENDER_PID" "$MCP_PID" 2>/dev/null || true' TERM INT
wait -n "$BLENDER_PID" "$MCP_PID" || true
echo "entrypoint: Blender or the MCP server exited; stopping" >&2
kill "$BLENDER_PID" "$MCP_PID" 2>/dev/null || true
exit 1
