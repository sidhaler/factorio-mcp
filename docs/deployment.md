# Deployment guide

This guide adds the bridge and a Caddy reverse proxy to an existing Docker Compose project that
runs `factoriotools/factorio` as the service `factorio`. The game service is not modified.

Conventions: commands marked LOCAL run on your workstation, HOST on the server. Placeholders:

| Placeholder | Meaning |
| --- | --- |
| `your-server` | SSH host of the server |
| `/opt/factorio-compose` | directory of the existing compose project (called `<project>` below) |
| `/opt/factorio` | game data directory (`config/`, `mods/`, `saves/`), owned by uid/gid 845 |
| `mcp.example.com` | public DNS name of the MCP endpoint |

Adjust the host paths in `deploy/prod/docker-compose.override.yml` (`/opt/factorio/config`,
`/opt/factorio/mods`) if your data directory differs. No secret belongs in this guide or in your
shell history: the RCON password, game password and tokens stay in files and a password manager.

> **Warning: never run an unfiltered `docker compose logs factorio`.** The image prints its full
> command line, including `--rcon-password <secret>`, into the container log. Always filter:
> `docker compose logs --tail 100 factorio | grep -v -i 'rcon-password'`.

## 0. Design notes

- **Mounts.** The bridge derives the mods directory as `<FMCP_CONFIG_DIR>/../mods`, so the
  override mounts `config` and `mods` read-only under `/factorio` and sets
  `FMCP_CONFIG_DIR=/factorio/config` and `FMCP_RCON_PASSWORD_FILE=/factorio/config/rconpw`.
- **Networks.** `bridge` is on the project's `default` network (reaches `factorio:27015`; RCON is
  not published) and on `fmcp_internal` (subnet `10.89.250.0/24`, shared with Caddy only). Static
  addresses: Caddy `10.89.250.10`, bridge `10.89.250.20`. The bridge listens on its internal
  address only; Caddy is not on `default`. `fmcp_internal` is deliberately not `internal: true`
  because Caddy needs outbound access for ACME. `FMCP_TRUSTED_PROXY_CIDR=10.89.250.10/32`.
- **Host allowlist.** `FMCP_ALLOWED_HOSTS` is `${FMCP_DOMAIN}`; other `Host` headers get 421.
- **IPv4 only.** Caddy is published as `0.0.0.0:443`. If IPv6 were published while
  `fmcp_internal` is IPv4-only, Docker's proxy would forward every IPv6 client from one gateway
  address and they would share one rate-limit bucket. Give the MCP endpoint its own name with an
  **A record only**. If it ever gets an AAAA record, enable IPv6 on `fmcp_internal` first and
  publish `[::]:443`.
- **TLS.** Only TLS-ALPN-01 is used, so port 80 stays closed. Certificate state lives in the
  `caddy-data` volume; do not delete it needlessly (Let's Encrypt rate limits).
- **Caddy runs unprivileged** as uid 1000 and listens on 8443; Docker maps public 443 to 8443 and
  the ACME challenge is answered on 8443 (`alt_tlsalpn_port`). Only `/mcp` is proxied.
- **Docker and UFW.** Docker publishes ports through its own iptables rules, which bypass UFW.
  A `ufw allow 443/tcp` rule documents intent; the published-ports list in the override is what
  really limits exposure.

## 1. Preflight (HOST)

```sh
cd <project>
docker compose ps                                  # factorio running
ip -4 route | grep 10.89.250 || echo "subnet free" # must print "subnet free"
dig +short mcp.example.com A                       # must print this host's public IPv4
dig +short mcp.example.com AAAA                    # must be EMPTY
```

If `10.89.250.0/24` is taken, pick another free /24 and change it everywhere in the override:
`ipam.config.subnet`, both `ipv4_address` values, `FMCP_LISTEN_HOST`, `FMCP_TRUSTED_PROXY_CIDR`
and the bridge healthcheck.

## 2. Backup (HOST)

Make a fresh backup of the game data with your usual procedure, then keep copies of the files
this guide changes:

```sh
cp -a /opt/factorio/mods/mod-list.json /opt/factorio/mods/mod-list.json.bak-pre-fmcp
cp -a <project>/docker-compose.yml <project>/docker-compose.yml.bak-pre-fmcp
```

## 3. Build and ship the images (LOCAL)

```sh
docker build --platform linux/amd64 -t factorio-mcp-bridge:0.1.0 bridge/
docker build --platform linux/amd64 -t factorio-mcp-caddy:0.1.0 deploy/caddy/
docker save factorio-mcp-bridge:0.1.0 factorio-mcp-caddy:0.1.0 | gzip | ssh your-server 'gunzip | docker load'
scripts/build_mod.sh                               # -> dist/mcp-advisor_0.1.0.zip
# stage files in a private (0700) directory, not in world-writable /tmp
STAGE=$(ssh your-server 'mktemp -d'); echo "$STAGE"
scp dist/mcp-advisor_0.1.0.zip deploy/prod/docker-compose.override.yml deploy/prod/Caddyfile \
  "your-server:$STAGE/"
```

On the HOST set `STAGE=<printed path>` in each new shell before steps 5 and 6. (You can instead
download the published zip from the [mod portal](https://mods.factorio.com/mod/mcp-advisor) or
GitHub Releases. Players' clients download mods only from the portal, so the server must run the
exact portal file: compare its SHA-1 with the one the portal shows.)

## 4. Check that nobody is online (HOST)

RCON is not published, so talk to the container's IP. The password is read from the file inside
Python and never printed or put on a command line:

```sh
IP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(cd <project> && docker compose ps -q factorio)")
sudo python3 - "$IP" <<'PY'
import socket, struct, sys
host = sys.argv[1]
pw = open("/opt/factorio/config/rconpw", "rb").read().strip()
s = socket.create_connection((host, 27015), timeout=5)
def send(i, t, body):
    p = struct.pack("<ii", i, t) + body + b"\x00\x00"
    s.sendall(struct.pack("<i", len(p)) + p)
def recv():
    n = struct.unpack("<i", s.recv(4))[0]
    d = b""
    while len(d) < n:
        d += s.recv(n - len(d))
    return struct.unpack("<ii", d[:8]), d[8:-2].decode(errors="replace")
send(1, 3, pw)
if recv()[0][0] != 1:   # Factorio sends exactly one auth reply; id -1 means a wrong password
    sys.exit("RCON auth failed")
send(2, 2, b"/players online")
print(recv()[1])
PY
```

Expected: `Online players (0):`. If anyone is online, wait. Installing the mod restarts the server.

## 5. Install the mod (HOST)

```sh
sudo install -o 845 -g 845 -m 644 "$STAGE/mcp-advisor_0.1.0.zip" /opt/factorio/mods/
# add the mod to mod-list.json if absent (idempotent), keep ownership 845:845
sudo jq 'if any(.mods[]; .name=="mcp-advisor") then . else .mods += [{"name":"mcp-advisor","enabled":true}] end' \
  /opt/factorio/mods/mod-list.json | sudo tee /opt/factorio/mods/mod-list.json.new >/dev/null
sudo chown 845:845 /opt/factorio/mods/mod-list.json.new
sudo mv /opt/factorio/mods/mod-list.json.new /opt/factorio/mods/mod-list.json

# RCON password: readable by its owner only (the bridge runs as 845)
sudo chown 845:845 /opt/factorio/config/rconpw
sudo chmod 600 /opt/factorio/config/rconpw

cd <project> && docker compose restart factorio     # loads the mod; the save is unchanged
# never print the raw log: drop the line with the RCON password first
docker compose logs --tail 40 factorio | grep -v -i 'rcon-password' | grep -i -E "mcp-advisor|error" || true
```

Wait until the server is up again (about a minute) before continuing. Every player needs the same
mod version.

## 6. Bring the stack up (HOST)

```sh
cd <project>
echo 'FMCP_DOMAIN=mcp.example.com' | sudo tee -a .env >/dev/null   # or copy deploy/prod/.env.example
sudo install -o root -g root -m 644 "$STAGE/docker-compose.override.yml" ./docker-compose.override.yml
sudo install -o root -g root -m 644 "$STAGE/Caddyfile" ./Caddyfile
rm -rf "$STAGE"; unset STAGE
docker compose config -q && echo "compose OK"       # base + override merge
sudo ufw allow 443/tcp
docker compose up -d bridge caddy                   # factorio is not recreated
docker compose ps
docker compose logs --tail 30 caddy                 # look for "certificate obtained successfully"
```

## 7. Verify

### 7.1 Public endpoint (LOCAL)

```sh
curl -sS -o /dev/null -w '%{http_code}\n' -X POST https://mcp.example.com/mcp    # 401
curl -sS -o /dev/null -w '%{http_code}\n' https://mcp.example.com/               # 404
curl -sS -o /dev/null -w '%{http_code}\n' -X POST https://mcp.example.com/mcp/x  # 404, only /mcp
curl -sI https://mcp.example.com/ | grep -i -E 'strict-transport|nosniff|^server' # HSTS, nosniff, no Server
curl -sS -m 5 -o /dev/null http://mcp.example.com/ ; echo "exit=$?"               # fails: port 80 closed
```

### 7.2 Network isolation (HOST): both commands must FAIL

```sh
cd <project>
# (a) Caddy must not reach the game's RCON
FIP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(docker compose ps -q factorio)")
docker compose exec caddy nc -zv -w 3 "$FIP" 27015          # must FAIL (timeout / unreachable)
# (b) the game network must not reach the bridge (uses the already loaded image)
docker run --rm --network <project>_default --entrypoint python factorio-mcp-bridge:0.1.0 \
  -c 'import socket; socket.create_connection(("10.89.250.20", 8000), 3)'   # must FAIL (TimeoutError)
```

`<project>_default` is the project's default network name (`docker network ls`). If either
command connects, stop: the network layout is not what this guide assumes.

### 7.3 The bridge sees real client addresses

From your workstation send 21 requests with a wrong token (this triggers the lockout on purpose):

```sh
for i in $(seq 21); do
  curl -sS -o /dev/null -w '%{http_code} ' -X POST https://mcp.example.com/mcp \
    -H 'Authorization: Bearer wrong'; done; echo      # twenty 401, then 429
```

On the HOST: `cd <project> && docker compose logs bridge | grep -i lockout`. The logged client
bucket must be your workstation's public IPv4 address, **not** a `10.x` or `172.x` gateway
address (that would mean every client shares one bucket: check that Caddy is the only trusted
proxy and that no IPv6 path exists). While locked out, a request with your valid token still
works; the lockout ends after 60 seconds without further failures.

## 8. Create a token and connect Claude Code

```sh
cd <project>
# `exec` into the running bridge: `compose run` would fail, the static address is in use
docker compose exec -T bridge factorio-mcp token create --name claude-code --scopes read,chat --expires 90d
# prints the token ONCE on stdout: store it in a password manager, never in history or chat
docker compose exec -T bridge factorio-mcp token list
```

Shortest path, from your workstation in **one line** (`token create` writes only the token to
stdout, so it goes straight into a variable and is never shown; tools that start a new shell per
command lose the variable between lines). An existing `factorio` entry is replaced, so the line
can be re-run; `claude mcp add` prints the header as `[REDACTED]`:

```sh
claude mcp remove factorio -s user 2>/dev/null; FMCP_TOKEN=$(ssh your-server 'cd <project> && docker compose exec -T bridge factorio-mcp token create --name claude-code --scopes read,chat --expires 90d') && claude mcp add --scope user --transport http factorio https://mcp.example.com/mcp --header "Authorization: Bearer ${FMCP_TOKEN}" && echo "factorio MCP added"; unset FMCP_TOKEN
```

If a run fails half-way, revoke the orphaned token (`token list`, then `token revoke <ID>`).

Or, on your workstation, with a token you already hold (read without echo, no history entry):

```sh
printf 'Token: '; read -rs FMCP_TOKEN; echo
claude mcp add --transport http factorio https://mcp.example.com/mcp \
  --header "Authorization: Bearer ${FMCP_TOKEN}"
unset FMCP_TOKEN
```

Use `--scopes read` for read-only clients. Revoke with
`docker compose exec -T bridge factorio-mcp token revoke <ID>` or `revoke all`.

## 9. Routine

- Logs: `docker compose logs -f bridge caddy` (json-file, 3 x 10 MB rotation).
- Update the bridge or Caddy: rebuild, `docker save | docker load` (step 3), then
  `docker compose up -d bridge caddy`. Tokens, snapshots and the audit log live in `fmcp-data`.
- Back up `fmcp-data` if the audit trail matters. It holds `tokens.sqlite3` (token hashes),
  `snapshots.sqlite3` and `audit.log`, so the archive is sensitive. Both databases use WAL mode:
  stop the bridge first so the copy is consistent, and keep the archive owner-only:

  ```sh
  docker compose stop bridge
  docker run --rm -v <project>_fmcp-data:/d:ro -v "$PWD":/b alpine \
    sh -c 'umask 077 && tar czf /b/fmcp-data.tgz -C /d .'
  docker compose start bridge
  chmod 600 fmcp-data.tgz
  ```
- Caddy runs as uid 1000. If `caddy-data` / `caddy-config` volumes were created by a Caddy running
  as root, Caddy fails with `permission denied`; fix once with
  `docker run --rm -v <project>_caddy-data:/data -v <project>_caddy-config:/config alpine chown -R 1000:1000 /data /config`.

## 10. Rollback

```sh
cd <project>
docker compose rm -sf bridge caddy                  # stop and remove the new services
rm -f docker-compose.override.yml Caddyfile
sudo ufw delete allow 443/tcp
docker network rm <project>_fmcp_internal 2>/dev/null || true
# optional: forget state (tokens, snapshots, certificates)
docker volume rm <project>_fmcp-data <project>_caddy-data <project>_caddy-config
# remove the mod
sudo rm /opt/factorio/mods/mcp-advisor_0.1.0.zip
sudo cp -a /opt/factorio/mods/mod-list.json.bak-pre-fmcp /opt/factorio/mods/mod-list.json
docker compose restart factorio
```

If the world misbehaves after the mod restart, restore the backup from step 2 and restart
`factorio`. Remove the `FMCP_DOMAIN` line from `.env` if you no longer need it.
