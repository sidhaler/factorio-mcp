# Caddy as an unprivileged user (uid/gid 1000). Build context: ./deploy/caddy
#   docker build --platform linux/amd64 -t factorio-mcp-caddy:0.1.0 deploy/caddy/
# Caddy listens on 8443 (unprivileged); docker publishes host 443 -> 8443.

# caddy:2
FROM caddy@sha256:4851e54a46b206517c574821bb5cc67f170d2156041e9fbc4c9193b45e84a75b

# The upstream image gives /usr/bin/caddy the file capability cap_net_bind_service. Port 8443
# does not need it, and with `cap_drop: [ALL]` a binary whose file capabilities cannot be granted
# may be refused at exec, so strip it (least privilege either way).
# /data and /config are the mount points of the named volumes; a new volume inherits this ownership.
RUN setcap -r /usr/bin/caddy \
    && mkdir -p /data /config \
    && chown -R 1000:1000 /data /config

USER 1000:1000
