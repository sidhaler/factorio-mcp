# Local end-to-end test of the production stack

Runs the *real* `../prod/docker-compose.override.yml` against a disposable Factorio 2.1.25 server,
with Caddy using `tls internal` on `https://localhost:8443`. Nothing here is used in production.

Files: `docker-compose.base.yml` (stand-in for the production base compose: server `factorio`),
`docker-compose.local.yml` (swaps host paths, publishes Caddy on 127.0.0.1:8443 -> 8443), `Caddyfile`
(prod Caddyfile with `localhost` + `tls internal`). Both images are built locally, as in production.

```sh
# from the repo root
docker build --platform linux/amd64 -t factorio-mcp-bridge:0.1.0 bridge/
docker build --platform linux/amd64 -t factorio-mcp-caddy:0.1.0 deploy/caddy/
scripts/build_mod.sh
D=$(mktemp -d); mkdir -p "$D"/{config,mods,saves,script-output}
cp dist/mcp-advisor_*.zip "$D/mods/"
echo '{"mods":[{"name":"base","enabled":true},{"name":"mcp-advisor","enabled":true}]}' > "$D/mods/mod-list.json"
python3 -c "import secrets;print(secrets.token_urlsafe(24),end='')" > "$D/config/rconpw"
chmod -R a+rwX "$D"          # container uid 845 must read/write (prod uses real 845 ownership)

cd deploy/local
export COMPOSE_PROJECT_NAME=fmcplocal FMCP_LOCAL_DATA="$D"
export FMCP_DOMAIN=mcp.example.com   # required by the production override; the local site is `localhost`
C="docker compose -f docker-compose.base.yml -f ../prod/docker-compose.override.yml -f docker-compose.local.yml"
$C up -d
# `exec`, not `run`: the bridge's static address is already in use by the running container.
TOKEN=$($C exec -T bridge factorio-mcp token create --name t --scopes read,chat 2>/dev/null)
curl -sk -o /dev/null -w '%{http_code}\n' -X POST https://localhost:8443/mcp   # 401 (no token)
curl -sk -o /dev/null -w '%{http_code}\n' https://localhost:8443/              # 404
curl -sk -o /dev/null -w '%{http_code}\n' -X POST https://localhost:8443/mcp/x # 404 (only /mcp)
$C exec caddy ps -o user,args                 # caddy runs as uid 1000
# then initialize + tools/call server_status with `Authorization: Bearer $TOKEN`
$C down -v                    # removes containers, networks and volumes
```

Caddy logs "failed to install root certificate ... tee" for `tls internal`: harmless, it only tries
to add its local CA to the container trust store (use `curl -k`).
