# Blender 5.3 + MCP for Blender, GPU (Cycles CUDA/OptiX) and an HTTP MCP endpoint.
# The add-on refuses to run under `blender -b`, so Blender runs with its normal UI
# on a virtual X display (Xvfb). The UI draws in software (Mesa llvmpipe); Cycles
# renders on the NVIDIA GPU passed in by the NVIDIA container runtime.
FROM ubuntu:24.04

ARG BLENDER_SERIES=5.3
ARG BLENDER_VERSION=5.3.0
ARG BLENDER_SHA256=dacb8264197a3f7fda6001285a5a506fc97ee943881261c2c3bd63c882f22e05
ARG MCP_FOR_BLENDER_VERSION=2.4.0

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl xz-utils tini xvfb xauth \
        libx11-6 libxi6 libxxf86vm1 libxfixes3 libxrender1 libxcursor1 libxinerama1 libxrandr2 \
        libxkbcommon0 libxkbcommon-x11-0 libsm6 libice6 libdbus-1-3 libfontconfig1 libfreetype6 \
        libgl1 libegl1 libglx-mesa0 libgl1-mesa-dri libvulkan1 mesa-vulkan-drivers \
        libwayland-client0 libwayland-cursor0 libwayland-egl1 libdecor-0-0 \
    && rm -rf /var/lib/apt/lists/*

# Official Blender build, checksum-verified
RUN curl -fsSL -o /tmp/blender.tar.xz \
        "https://download.blender.org/release/Blender${BLENDER_SERIES}/blender-${BLENDER_VERSION}-linux-x64.tar.xz" \
    && echo "${BLENDER_SHA256}  /tmp/blender.tar.xz" | sha256sum -c - \
    && mkdir -p /opt/blender \
    && tar -xJf /tmp/blender.tar.xz -C /opt/blender --strip-components=1 \
    && rm /tmp/blender.tar.xz

# MCP for Blender (server side) in its own venv
COPY --from=ghcr.io/astral-sh/uv:0.11.7 /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python
RUN uv venv --python 3.12 /opt/mcp \
    && uv pip install --python /opt/mcp/bin/python "mcp-for-blender==${MCP_FOR_BLENDER_VERSION}"

RUN useradd -m -u 1001 -s /bin/bash blender && mkdir -p /data && chown blender:blender /data

COPY --chmod=755 entrypoint.sh /usr/local/bin/entrypoint.sh
COPY serve_http.py status.py status.html /opt/mcp-http/
COPY --chown=blender:blender gpu_setup.py /home/blender/.config/blender/${BLENDER_SERIES}/scripts/startup/gpu_setup.py

USER blender
ENV HOME=/home/blender \
    BLENDER_MCP_DISABLE_TELEMETRY=1 \
    BLENDERMCP_NO_UPDATE_CHECK=1

# Install the add-on and enable it in the saved preferences (localhost:9876, auto-start)
RUN /opt/mcp/bin/mcp-for-blender install-addon \
        --addons-dir "/home/blender/.config/blender/${BLENDER_SERIES}/scripts/addons" \
    && /opt/blender/blender --background --factory-startup --python-expr "\
import addon_utils, bpy; \
assert addon_utils.enable('blender_mcp', default_set=True) is not None, 'add-on failed to load'; \
bpy.context.preferences.view.show_splash = False; \
bpy.ops.wm.save_userpref(); \
print('MCPFB add-on enabled')" 2>&1 | tee /tmp/enable.log \
    && grep -q "MCPFB add-on enabled" /tmp/enable.log

WORKDIR /data
EXPOSE 8765 8766
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
