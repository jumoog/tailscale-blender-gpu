#!/bin/sh
# Runs in the Tailscale sidecar before tailscaled starts, so the rules exist
# before the node is reachable. The Blender container shares this network
# namespace, so the rules apply to it too. Fails closed: any error stops the
# container and nothing joins the tailnet.
set -eu

BLENDER_UID=1001
MCP_PORT=8765
STATUS_PORT=8766

# Blender (uid 1001) may answer connections and use the internet (asset
# downloads), but must not open connections into the tailnet, the home LAN or
# the Docker host.
iptables -N blender-egress
iptables -A blender-egress -o lo -j RETURN
iptables -A blender-egress -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
iptables -A blender-egress -o tailscale0 -j REJECT
for net in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 169.254.0.0/16; do
    iptables -A blender-egress -d "$net" -j REJECT
done
iptables -I OUTPUT 1 -m owner --uid-owner "$BLENDER_UID" -j blender-egress

# The MCP/file and status ports are only reachable through Tailscale, not from the Docker network.
for p in "$MCP_PORT" "$STATUS_PORT"; do
    iptables -I INPUT 1 -p tcp --dport "$p" -i eth0 -j DROP
done

echo "firewall: Blender egress locked down, ports $MCP_PORT/$STATUS_PORT only on tailscale0"
exec /usr/local/bin/containerboot
