# Deployment Runbook

Production runs on a Hetzner VPS with Coolify, from `docker-compose.coolify.yml`: Traefik does TLS and routing
through the labels in that file (see also `docs/adr/001-remote-mcp-server.md`).

`docker-compose.yml` (own nginx + certbot, no Coolify) is not used in production and only its `db` service starts today:
[issue 42](https://github.com/pguerrerolinares/ai-news-platform/issues/42).

## Setup in Coolify

**Prerequisites:**
1. Traefik proxy must be **running** in Coolify (Servers → localhost → Proxy → Start)
2. The `coolify` Docker network must exist and have IPv6 **disabled** (see Troubleshooting)
3. "Connect to Predefined Network" must be **enabled** in the service settings

**How it works:**
- `docker-compose.coolify.yml` has Traefik labels on the `frontend` and `mcp` services
- Both use `expose` (NOT `ports`) so traffic routes through Traefik
- Traefik terminates SSL with Let's Encrypt and forwards internally
- HTTP requests are redirected to HTTPS via middleware
- The `mcp` service is reachable at `https://pguerrero.me/ai-news/mcp` (MCP router has priority=100, above the frontend's 50, so it matches before the SPA catch-all — see `docs/adr/001-remote-mcp-server.md`)

**Configuration:**
1. In Coolify UI → **Environment Variables** → set the values of `.env.example`: at least `POSTGRES_PASSWORD`, `JWT_SECRET` (32+ characters), `ANTHROPIC_API_KEY`, `EMBEDDING_API_KEY` and `CORS_ORIGINS=https://pguerrero.me`. The compose file builds `DATABASE_URL` and `DATABASE_URL_SYNC` itself
2. Click **Redeploy**
3. Verify:
   ```bash
   # Should return 200 with Strict-Transport-Security header
   curl -I https://pguerrero.me/ai-news/

   # Should redirect to HTTPS
   curl -I http://pguerrero.me/ai-news/

   # API through the frontend's nginx: {"status":"healthy",...}
   curl https://pguerrero.me/ai-news/health

   # Certificate check
   openssl s_client -connect pguerrero.me:443 -brief
   ```

## Routine Deploy

Merge to main -> CI passes -> the Deploy job calls the Coolify webhook -> Coolify rebuilds and restarts the containers.
`api` and `pipeline-cron` run `alembic upgrade head` on start.

The Deploy job in green only means that the webhook answered. Check the deployment in the Coolify UI, or:

```bash
./scripts/health_check.sh https://pguerrero.me/ai-news/health 300
```

The old version keeps answering until the containers are replaced, so a healthy answer alone does not prove the new one is up.

To stop automatic deploys, set the GitHub variable `COOLIFY_DEPLOY_ENABLED` to `false`.

## Rollback

Redeploy a previous version from the deployment history in the Coolify UI, or revert the commit on main. Neither undoes
migrations: run `alembic downgrade <revision>` in the `api` container first if the reverted commit added one.

## Troubleshooting: Coolify + Traefik

### Traefik won't start: IPv6 ParseAddr error

**Symptom:** `ParseAddr("fdcc:...::1/64"): unexpected character, want colon`

**Cause:** The `coolify` Docker network has IPv6 enabled, and Traefik v3.x can't parse IPv6 addresses with CIDR notation.

**Fix:**
```bash
# 1. Disconnect all containers from the coolify network
for c in $(docker network inspect coolify -f '{{range .Containers}}{{.Name}} {{end}}'); do
  docker network disconnect -f coolify "$c" 2>/dev/null
done

# 2. Recreate without IPv6
docker network rm coolify
docker network create coolify --driver bridge

# 3. Reconnect Coolify's own containers (CRITICAL — do this immediately!)
docker network connect coolify coolify
docker network connect coolify coolify-db
docker network connect coolify coolify-redis
docker network connect coolify coolify-realtime
docker network connect coolify coolify-sentinel
docker restart coolify coolify-db coolify-redis coolify-realtime coolify-sentinel

# 4. Start Traefik from Coolify UI (Servers → localhost → Proxy → Start)
# 5. Redeploy your app to reconnect its containers to the network
```

### Site down after changing ports→expose

**Symptom:** Neither HTTP nor HTTPS responds after changing `ports: "80:80"` to `expose: "80"`.

**Cause:** Traefik proxy is not running. Without Traefik, `expose` only makes the port visible within the Docker network — no host binding.

**Fix:** Start Traefik in Coolify (Servers → localhost → Proxy → Start), then redeploy.

**Prevention:** Always verify Traefik is running before switching from `ports` to `expose`:
```bash
docker ps | grep coolify-proxy
```

### POSTGRES_PASSWORD mismatch after changing password

**Symptom:** API container is unhealthy, logs show authentication errors.

**Cause:** `POSTGRES_PASSWORD` env var only sets the password on first DB initialization. If the volume already exists, PostgreSQL ignores the env var.

**Fix:**
```bash
# Enter the DB container
docker exec -it $(docker ps -qf "ancestor=pgvector/pgvector:pg16") bash

# Inside the container: temporarily allow passwordless access
sed -i 's/scram-sha-256/trust/g' /var/lib/postgresql/data/pg_hba.conf
su - postgres -c "/usr/lib/postgresql/16/bin/pg_ctl reload -D /var/lib/postgresql/data"

# Change password to match the env var
psql -U ainews -d ainews -c "ALTER USER ainews WITH PASSWORD 'NEW_PASSWORD';"

# Restore secure authentication
sed -i 's/trust/scram-sha-256/g' /var/lib/postgresql/data/pg_hba.conf
su - postgres -c "/usr/lib/postgresql/16/bin/pg_ctl reload -D /var/lib/postgresql/data"
exit
```
Then redeploy in Coolify.

### Duplicate env vars in Coolify

**Symptom:** Coolify shows two entries for the same variable (e.g., two `POSTGRES_PASSWORD` with different values).

**Cause:** Coolify creates separate entries for each `${VAR}` reference in the compose file. If `POSTGRES_PASSWORD` appears in `db`, `api`, and `pipeline-cron` services, Coolify may create duplicates.

**Prevention:** Only set each variable once in Coolify's Environment Variables. Delete duplicates immediately if they appear — the last value wins and may cause mismatches.

### Browser shows "not secure" after enabling HTTPS

**Symptom:** HTTPS works (valid cert) but browser shows "not secure" warning.

**Cause:** Browser cached the HTTP version from before the migration.

**Fix:** Clear browser cache for the domain, or open in incognito. The HSTS header (`max-age=31536000`) will force HTTPS for future visits automatically.
