# tailscale-blender-gpu

Blender 5.3 with GPU rendering, controllable by AI agents (Claude, Codex, …) over
[MCP](https://modelcontextprotocol.io), reachable only through Tailscale.

- **Blender 5.3.0** (official build, checksum-verified) running on a virtual display (Xvfb),
  with Cycles on the NVIDIA GPU (CUDA; OptiX where the host supports it, not under WSL2)
- **[MCP for Blender](https://github.com/ahujasid/mcp-for-blender) 2.4.0** add-on, served as a
  streamable-HTTP MCP endpoint
- **File endpoint** to move models in and renders out
- **Status page** showing whether a job is running, GPU load, the latest render and recent jobs
- **Tailscale sidecar**: the stack joins your tailnet as its own machine; no host ports are published
- **Egress firewall**: code running in Blender can't open connections into the tailnet, private
  networks or the Docker host — only the internet

## Requirements

- Docker with the NVIDIA Container Toolkit (Linux), or Docker Desktop with WSL2 GPU support (Windows)
- An NVIDIA GPU and driver
- A Tailscale account

## Start

```sh
cp .env.example .env      # adjust TS_HOSTNAME / MCP_ALLOWED_HOSTS
docker compose up -d --build
docker compose logs tailscale   # open the login URL once (or set TS_AUTHKEY in .env)
```

After the node has joined, add its full MagicDNS name and Tailscale IP to `MCP_ALLOWED_HOSTS`
in `.env` and run `docker compose up -d` again.

### Prebuilt image

Instead of building locally, you can use the image
built by GitHub Actions: `ghcr.io/jumoog/tailscale-blender-gpu` (2.7 GB unpacked, about
750 MB download). Tags: the Blender version (`5.3.0`), `latest`, and `sha-<commit>`.

```sh
echo "BLENDER_IMAGE=ghcr.io/jumoog/tailscale-blender-gpu:5.3.0" >> .env
docker compose pull blender
docker compose up -d
```

Check the GPU was picked up:

```sh
docker compose logs blender | grep gpu_setup
# [gpu_setup] Cycles uses CUDA: ['NVIDIA GeForce RTX …']
```

## Use

| What | Endpoint |
|---|---|
| MCP | `http://blender-gpu:8765/mcp` |
| List files | `GET http://blender-gpu:8765/files/` |
| Download | `GET http://blender-gpu:8765/files/<path>` |
| Upload | `PUT http://blender-gpu:8765/files/<path>` (creates folders) |
| Delete | `DELETE http://blender-gpu:8765/files/<path>` |
| Status page | `http://blender-gpu:8766/` (JSON at `/api/status`) |

```sh
claude mcp add --transport http blender-gpu http://blender-gpu:8765/mcp

curl -T model.blend http://blender-gpu:8765/files/in/model.blend
curl http://blender-gpu:8765/files/
curl -O http://blender-gpu:8765/files/out/render.png
```

Inside Blender, files live under `/data/` (the `blender-data` volume), e.g. `/data/in/model.blend`.
Render to `/data/out/` to fetch results.

### Status page

Open `http://blender-gpu:8766/` in a browser. It refreshes every 1.5 s and shows:

- **Busy / Idle** with a running timer; the browser tab title shows it too
- **Current job**: MCP tool, which client and Tailscale IP sent it, and the code being run
- **GPU**: load, memory, temperature and power from `nvidia-smi`
- **Latest output**: preview of the newest image in `/data/out` and the last few files
- **Recent jobs**: the last 25 tool calls with duration and result

MCP for Blender talks to Blender over a blocking socket, so the MCP server (8765) can't answer
anything else while Blender works. The status page therefore runs its own small server in a
separate thread on 8766 and keeps answering during long renders. Job history lives in memory
and resets when the container restarts.

## Sharing with someone outside your tailnet

Share the machine from the Tailscale admin console (Machines → the node → ⋯ → Share) instead of
handing out an auth key. The other person only sees this one machine. Shared machines keep their
Tailscale IP, so `http://100.x.y.z:8765/mcp` works for them even if the name doesn't resolve.

### Access rule

With the default allow-all policy, the share works right away. With a custom policy, people you
share with can't reach the node until you add a grant (Access controls in the admin console).
Machine names aren't valid destinations on their own, so define a host alias first:

```jsonc
{
  "hosts": {
    "blender-gpu": "100.x.y.z"   // the node's Tailscale IP: docker compose exec tailscale tailscale ip -4
  },

  "grants": [
    // … your existing grants …
    {"src": ["autogroup:shared"], "dst": ["blender-gpu"], "ip": ["tcp:8765", "tcp:8766"]}
  ]
}
```

`tcp:8765` is MCP and files, `tcp:8766` the status page. Leave out 8766 if shared users shouldn't
see the status page.

- `autogroup:shared` covers everyone who accepted a share from you. To allow one person only,
  use their login instead, e.g. `"src": ["friend@github"]`.
- Without the `hosts` entry, saving fails with `dst="blender-gpu": invalid address`. Using the
  IP directly (`"dst": ["100.x.y.z"]`) works too.
- On the older `acls` syntax the same rule is
  `{"action": "accept", "src": ["autogroup:shared"], "dst": ["blender-gpu:8765,8766"]}`, with the
  same `hosts` entry.

To check the rule took effect, list what the node accepts (needs `jq`). A rule whose
destination is `<node IP>/32:8765` with the other person's device IPs as sources means they're in:

```sh
docker compose exec -T tailscale tailscale debug netmap \
  | jq -c '.PacketFilter[] | {from: .Srcs, to: [.Dsts[] | "\(.Net):\(.Ports.First)-\(.Ports.Last)"]}'
```

## Security

There is **no authentication** on the MCP, file or status endpoint. Anyone who can reach port 8765
can run arbitrary Python in Blender and read, write or delete everything in `/data`. Anyone who can
reach 8766 can see the code of running and recent jobs and download files from `/data` (read-only).
Protection comes from:

- **Tailscale only**: no published ports; `firewall.sh` drops ports 8765 and 8766 on the Docker network.
- **Add-on socket stays local**: Blender's own socket (9876) binds to `127.0.0.1`; with kernel-mode
  Tailscale it isn't reachable from the tailnet.
- **Egress lockdown**: `firewall.sh` runs in the Tailscale sidecar before `tailscaled` starts and
  rejects new outbound connections from the Blender user (uid 1001) to `tailscale0`,
  `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10` and `169.254.0.0/16`.
  If the rules fail to load, the container exits and never joins the tailnet.
- **No IPv6**: `ip6tables` isn't available in the WSL2 kernel, so IPv6 is disabled in the
  container instead of filtered.
- **Host header check**: requests must use a name listed in `MCP_ALLOWED_HOSTS`.

Use Tailscale ACLs to limit who can reach the node, and only share it with people you trust.

## Files

| File | Purpose |
|---|---|
| `Dockerfile` | Blender, MCP for Blender, add-on enabled in saved preferences |
| `compose.yaml` | Tailscale sidecar + Blender service with GPU |
| `firewall.sh` | Egress/ingress rules, then starts Tailscale |
| `entrypoint.sh` | Starts Xvfb, Blender and the HTTP MCP server |
| `serve_http.py` | MCP over streamable HTTP plus the `/files/` endpoint |
| `status.py` | Job tracking and the status server on 8766 |
| `status.html` | The status page |
| `gpu_setup.py` | Blender startup script: Cycles on OptiX/CUDA |
| `.github/workflows/image.yml` | Builds the image and pushes it to ghcr.io |

## License

[MIT](LICENSE) for the files in this repository.

Blender and [MCP for Blender](https://github.com/ahujasid/mcp-for-blender) (2.4.0, which this
image uses) are both licensed under the GPL (GPL-2.0-or-later and GPL-3.0-or-later). They aren't
part of this repository; the build downloads them. `serve_http.py` and `status.py` import
MCP for Blender, so a built image combines MIT and GPL code: if you distribute an image, the
GPL terms apply to it, including offering the corresponding source.

Source for the GPL components in the published image:

- Blender 5.3.0: <https://download.blender.org/source/blender-5.3.0.tar.xz>
- MCP for Blender 2.4.0: <https://pypi.org/project/mcp-for-blender/2.4.0/#files>
  (`mcp_for_blender-2.4.0.tar.gz`)
- Ubuntu 24.04 packages: the matching source packages in the Ubuntu archive
  (`apt-get source <package>`)
- Build instructions: the `Dockerfile` in this repository
