# Production deployment

This is the recommended low-cost shape for one creator or a small trusted team:

```text
phone / desktop browser ──HTTPS── Caddy ── localhost:8737 FreeBatch Studio
ChatGPT web ───────────────HTTPS /mcp──────┘       │
                                                    ├─ SQLite + durable task queue
                                                    ├─ FFmpeg / ffprobe / Piper
                                                    ├─ Agnes / AI Horde APIs
                                                    └─ private Cloudflare R2 references
```

Use one application process. SQLite plus the in-process polling/render workers are designed for one active server process; multiple Uvicorn workers could duplicate background work. Scale vertically first. Move the queue and database to managed services before adding replicas.

## Small VPS baseline

- Ubuntu 24.04 LTS, 2 vCPU, 4 GB RAM, and at least 40 GB SSD.
- A domain or subdomain pointed at the VPS.
- Caddy or Nginx for HTTPS. Do not expose Uvicorn directly to the internet.
- A dedicated unprivileged `freebatch` system account.
- SSH keys only, automatic security updates, and a firewall allowing SSH, 80, and 443.

Four GB is a practical minimum for FFmpeg assembly. Media generation remains remote, so no GPU is required. Keep generated masters in object storage or archive them off the VPS before disk pressure becomes a problem.

## Required configuration

Generate the deployment credential with a cryptographic random generator, for example:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Set at least:

```dotenv
HOST=127.0.0.1
PORT=8737
PUBLIC_BASE_URL=https://studio.example.com
MCP_ALLOWED_HOSTS=studio.example.com
FREEBATCH_ACCESS_TOKEN=<strong-random-secret>
AGNES_API_KEY=<provider-key>
FREE_ONLY_MODE=true
```

Install FFmpeg and ffprobe for final assembly. For free local narration, install Piper and set both `PIPER_PATH` and `PIPER_MODEL_PATH` to a trusted executable and voice model. The app reports these capabilities without exposing their filesystem paths.

## Private reference storage

Create a private Cloudflare R2 bucket and an API token restricted to that bucket. Configure:

```dotenv
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
R2_ACCESS_KEY_ID=<restricted-key-id>
R2_SECRET_ACCESS_KEY=<restricted-secret>
R2_BUCKET=freebatch-references
REFERENCE_URL_TTL_SECONDS=3600
```

Keep the bucket private. FreeBatch uploads generated object names and returns a short-lived signed HTTPS URL to the media provider. It never falls back to anonymous public file hosts. Add an R2 lifecycle rule that deletes `references/` objects after 1–7 days so temporary inputs do not accumulate.

## Reverse proxy

Proxy only to the loopback listener, preserve the public host, and apply request-size and connection limits. A minimal Caddy site is:

```caddy
studio.example.com {
    encode zstd gzip
    request_body {
        max_size 12MB
    }
    reverse_proxy 127.0.0.1:8737
}
```

Run the application with exactly one process:

```bash
/opt/freebatch/.venv/bin/python /opt/freebatch/run.py --no-browser --host 127.0.0.1 --port 8737
```

The launcher refuses a non-loopback bind without `FREEBATCH_ACCESS_TOKEN`. HTTPS termination and public exposure belong at the reverse proxy.

## Persistence and backups

Persist and back up all of the following together:

- `data/app.db` plus its SQLite WAL/SHM files during live operation;
- `data/outputs/`;
- `data/productions/`;
- the deployment `.env`, encrypted separately from media backups.

Use SQLite's online backup API or stop the service briefly before copying the database; do not copy only `app.db` while ignoring an active WAL. Keep at least daily backups with 7 daily and 4 weekly restore points, then test a restore on a separate directory. R2 can also hold encrypted backups, but use a different prefix and credential policy from temporary references.

## ChatGPT and MCP

The remote endpoint is:

```text
https://studio.example.com/mcp
```

Configure the same `FREEBATCH_ACCESS_TOKEN` as Bearer authentication for a single-user deployment. The MCP surface is intentionally narrow: capability checks, create/list/get production, approve script, start generation, queue assembly, and final status. It exposes no shell, arbitrary file access, secret retrieval, or generic URL fetch.

Current OpenAI product availability matters: custom remote MCP connections are configured and used on ChatGPT web, and OpenAI currently says custom MCP apps are not available on mobile. The FreeBatch web UI itself is responsive and works from a phone. See [OpenAI's current custom MCP guidance](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) before deployment because plan and surface availability can change.

A shared static token is appropriate only for one trusted operator. For multiple users, replace it with OAuth/OIDC through an identity provider and issue per-user, scoped, revocable tokens before publishing the connector broadly.

## Release security gate

Do not go live until all are true:

- HTTPS is valid and HTTP redirects to HTTPS.
- `FREEBATCH_ACCESS_TOKEN` is strong and absent from source control, logs, and screenshots.
- `/mcp` rejects missing/invalid authorization and its exact host allowlist is configured.
- The R2 bucket is private, credentials are bucket-scoped, and lifecycle deletion is enabled.
- FFmpeg and Piper binaries/models come from trusted sources and run as the unprivileged service account.
- The app, database, and media directories are not world-writable.
- Backups have been restored successfully at least once.
- Provider pricing/free status has been rechecked before a large run.
- The test suite and linter pass on the deployed revision.

No internet-facing system is “unhackable.” The practical target is least privilege, a small exposed surface, timely patching, monitoring, recoverable backups, and safe failure when dependencies are missing.
