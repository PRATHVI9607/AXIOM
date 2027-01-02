# AXIOM — Production Readiness Guide

AXIOM defaults to a zero-setup **local single-user** tool. To run it for a team /
in production, work through this checklist. Items are ordered by priority.

---

## 1. Turn auth ON (required before exposing beyond localhost)

```bash
# the server's real environment (compose `env_file`, systemd `EnvironmentFile`, a secret manager);
# a `.env` in the working directory may set only AXIOM_PORT and AXIOM_LOG_LEVEL
AXIOM_AUTH_REQUIRED=true
AXIOM_AUTH_PROVIDER=github
GITHUB_CLIENT_ID=...
GITHUB_CLIENT_SECRET=...
# RS256 signing keys (generate, keep private key secret):
#   openssl genrsa -out private.pem 2048
#   openssl rsa -in private.pem -pubout -out public.pem
# Preferred: point at files (mounted secrets). No newline-escaping pitfalls.
AXIOM_JWT_PRIVATE_KEY_PATH=/run/keys/jwt_private.pem
AXIOM_JWT_PUBLIC_KEY_PATH=/run/keys/jwt_public.pem
# Or inline PEM with real newlines, or "\n" escapes (single line):
# AXIOM_JWT_PRIVATE_KEY="-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----"
```

`axiom serve --host 0.0.0.0` (the container default) refuses to start without
`AXIOM_AUTH_REQUIRED=true` and parseable RS256 keys (`AXIOM_ALLOW_INSECURE=true` overrides; never in production).
`AXIOM_ALLOW_INSECURE` lifts only the demands for auth, RS256 and allowed roots. The server still
refuses to start with a broken key, an `AXIOM_JWT_DEV_SECRET` under 32 characters, several workers
without a shared key, or several workers on SQLite.
With auth on, the dashboard uses the GitHub OAuth flow and CI uses API keys
(`POST /api/v1/auth/apikeys`). The VS Code extension points at the server via
`axiom.serverUrl` + `AXIOM: Set API Token`.

### Access restrictions

- `AXIOM_ALLOWED_ROOTS`: required with auth on, on any bind address; projects must live under these directories.
  Use `{user}` (for example `/srv/repos/{user}`) to confine each user to their own subtree. It
  expands to the user's id (`id` in `GET /api/v1/auth/me`), not the username, so create the
  directory under that name. Roots are re-checked on every access: a project outside its owner's
  current roots (registered before the setting, or with no owner) answers 403 and can only be
  deleted. A shared root without `{user}` is first-come: whoever registers a directory first owns
  it, and others get 409 for it, its parents and its sub-directories (admins included).
- **Multi-tenant deployments need Landlock** (Linux 5.13+, `landlock` in
  `/sys/kernel/security/lsm`; container seccomp profiles must allow its system calls). With auth
  on, `POST /insights/{id}/impact` with `base` runs git and parses the repository in a sandbox
  that can read only the project directory, its git directory, the `.gitignore` and `.gitattributes`
  files of the directories above it, and system code; it writes nothing and opens no connection, so links swapped in during a request lead nowhere. It answers 501 to `base`
  when Landlock or `AXIOM_ALLOWED_ROOTS` is missing, on any bind address.
- Server-side git ignores `GIT_*` variables. If it reports "dubious ownership", set
  `safe.directory` in `/etc/gitconfig` or the server user's `~/.gitconfig`.
- `AXIOM_ALLOWED_HOSTS`: accepted Host headers.
- `AXIOM_GITHUB_ALLOWED_USERS` / `AXIOM_GITHUB_ALLOWED_ORGS`: who may sign up via GitHub. With both
  empty nobody new can, unless `AXIOM_OPEN_SIGNUP=true`. Users made with `axiom user add` can sign in
  with GitHub when their email is the primary, verified address of that GitHub account, whether or not
  they are on those lists: the lists are for sign-ups, an invitation needs no second one.
- **Behind a reverse proxy** AXIOM listens on loopback but is public. Set `AXIOM_BASE_URL` to the
  public URL: with a public name there or in `AXIOM_ALLOWED_HOSTS`, startup demands auth, RS256 keys
  and allowed roots, as for a public bind. A proxy that rewrites `Host` to `localhost` cannot be
  detected, so never put one in front of a server with auth off.
- **Login limits** per 60 s, failures only, shared by all replicas through the database: 10 per
  address and email, 30 per email, 60 per address (an IPv6 /64 counts as one). The address comes from
  `X-Forwarded-For` only when the proxy is in `FORWARDED_ALLOW_IPS` (default `127.0.0.1`). If your
  proxy has another address, set it, or all users share one limit.
- `AXIOM_EBPF_TOKEN`: shared secret for the tracer daemon; set the same value on both sides. With Helm GitOps (ArgoCD, `helm template`) set `secrets.values.ebpfToken` explicitly; otherwise every render generates a new token.
- `axiom check --base` reads `.axiomignore` from the base commit, so a PR cannot exempt itself.

## 2. Use PostgreSQL, not SQLite

SQLite is the local default. In production:
```bash
DATABASE_URL=postgresql+asyncpg://axiom:STRONGPASS@postgres:5432/axiom
```
Migrations: `axiom migrate` (also run by `axiom serve`; Helm runs it once as a post-install/pre-upgrade Job).
There is no `create_all` fallback; a failed migration stops startup.

**Multiple replicas:** `replicaCount > 1` (Helm) requires Postgres, never SQLite. The worker uses
advisory locks, snapshot version checks and optimistic saves there; `/ready` reports
`mode: multi-replica-safe`. Helm then uses RollingUpdate (maxUnavailable 0, maxSurge 1) and adds a
PodDisruptionBudget (minAvailable 1). Login limits are shared through the database. All workers and
replicas must sign with the same key: use RS256. Without it `WEB_CONCURRENCY > 1` and `uvicorn
--workers` are refused unless `AXIOM_JWT_DEV_SECRET` is set; separate hosts cannot be detected. CI runs the integration suite against real Postgres 16.

## 3. Deploy with Docker Compose or Kubernetes

**Compose (single host):**
```bash
make keys                         # RS256 keys into ./secrets (mounted read-only)
docker compose up --build -d      # api + postgres + chromadb, health-checked, API on 127.0.0.1:8000
docker compose exec api axiom user add --email you@yourco.com --role admin   # first admin
```
With auth on, that account is how you sign in without GitHub OAuth. The command prompts for a
password (12+ characters; `--password-stdin` for scripts). Outside Compose, run `axiom user add`
with the server's `DATABASE_URL` (the default SQLite path is relative to the working directory).
`--reset-password` changes an existing password; `axiom user list` shows the accounts.
**Kubernetes (Helm):**
```bash
helm install axiom k8s/helm/axiom \
  --set image.repository=ghcr.io/prathvi9607/axiom --set image.tag=3.5.0 \
  --set env.AXIOM_AUTH_REQUIRED=true --set ingress.enabled=true --set ingress.host=axiom.yourco.com
```
Put the DB password and JWT keys in a Kubernetes Secret, not `values.yaml`.

## 4. TLS / networking

- Terminate HTTPS at the ingress / load balancer (TLS 1.3).
- Lock CORS to your dashboard origin (`AXIOM_FRONTEND_URL`); the app already reads it.
- Do not expose Postgres / ChromaDB ports publicly.

## 5. eBPF runtime tracing (Linux hosts only)

Run the tracer as a **separate privileged process/sidecar**, never in the API pod
(Critical Rule #2). On a node: `sudo --preserve-env=AXIOM_EBPF_TOKEN python3 -m axiom.workers.ebpf_worker --port 8770`
(or `--token-file` with a 0600 file) with `CAP_BPF` + `CAP_PERFMON`, and the same token on the API. In k8s, a privileged DaemonSet. Off Linux, AXIOM
runs static-only automatically.

## 6. Models

- Risk scoring is transparent and CPU-only (calibrated security signals + capped complexity); no model weights or torch.
- ChromaDB persists embeddings; back up its volume.

## 7. CI/CD

- `.github/workflows/test.yml` runs the backend + frontend suites on every PR.
- `.github/workflows/axiom.yml` + `axiom-action/` gate PRs on risk (set repo secrets
  `AXIOM_SERVER_URL`, `AXIOM_API_TOKEN`, `AXIOM_PROJECT_ID`).

### Releases
Push a tag that matches the version (`git tag vX.Y.Z && git push origin vX.Y.Z`).
`.github/workflows/release.yml` then:
- publishes a GitHub Release (wheel, sdist, `.vsix`, notes from `CHANGELOG.md`)
- pushes `ghcr.io/<owner>/axiom:<tag>` and `:latest`

Publishing beyond GitHub:
- **PyPI:** add a trusted publisher on pypi.org (project `loki-axiom`, workflow `release.yml`, environment `pypi`), then set the repository variable `PYPI_PUBLISH=true`.
- **VS Code Marketplace:** on by default. Publisher `LokiPrathvi` has a trusted-publishing policy (repo `PRATHVI9607/AXIOM`, workflow `release.yml`, environment `marketplace`), so no token is stored.

## 8. Secrets & ops hygiene

- All secrets via env / secret manager. `.env`, `*.pem` are gitignored — keep it that way.
- Rotate the JWT signing key ~every 90 days and API keys as needed.
- Ship logs to your aggregator (`AXIOM_LOG_LEVEL=INFO`); `/metrics` is a stub to wire to Prometheus.

## 9. Distributing the VS Code extension

- Internal: share a built `.vsix` (`npx vsce package`) (`code --install-extension …`).
- Public: `vsce publish` to the Marketplace (needs a publisher + token).
- Set `axiom.serverUrl` to the hosted backend in the shared settings so teammates just install and go.

---

## Production checklist (tick before go-live)
- [ ] `AXIOM_AUTH_REQUIRED=true` + OAuth + RS256 keys set
- [ ] PostgreSQL, migrations applied via Alembic
- [ ] HTTPS at the edge, CORS locked, datastores private
- [ ] Secrets in a secret manager, not files/`values.yaml`
- [ ] eBPF tracer runs privileged + isolated (if used)
- [ ] CI green; risk gate wired on PRs
- [ ] Backups for Postgres + ChromaDB volumes
- [ ] Extension `serverUrl` points at the hosted backend
