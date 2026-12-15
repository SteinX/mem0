# Self-hosted release stack

This template preserves the Core, Sidecar, Dashboard and MCP routing used by the
self-hosted stack. It targets Core `v2.2.1-steinx.1`, Sidecar and Dashboard
`v0.3.11`, and MCP `0.1.5`. The Sidecar Dashboard build uses this Core release as
its baseline and applies its checked-in overlay.

Copy `.env.example` to a private `.env`, replace every credential placeholder,
and set the host bind paths to existing data directories. Compose bind paths
belong to the Docker daemon host, while build contexts belong to the machine
running Compose. The PostgreSQL initialization script lives at
`server/init-db.sh` in this repository. An existing deployment keeps its saved
model configuration, including its embedding URL and vector dimensions; a fresh
deployment must configure these through the API before writing memories.

The `agent-shared` network is external and must already exist. Review exposed
ports and use a TLS reverse proxy for remote clients. Build the ingress locally
from its pinned Nginx image, then use the published application images:

```sh
docker compose --env-file .env -f docker-compose.unraid.yaml config --quiet
docker compose --env-file .env -f docker-compose.unraid.yaml build mem0-ingress
docker compose --env-file .env -f docker-compose.unraid.yaml up -d
```

For an existing stack, take database and configuration backups first, retain the
previous image digests, and upgrade one service at a time. Core runs Alembic on
startup; Sidecar migrates its database to `0010_add_recovery_scan_index`. The
MCP image and Compose service use SIGINT for shutdown. Nginx resolves container
names again after replacements and strips external caller-context headers.

The `tools` profile includes the authenticated ingress canary. Its credential
must be a dedicated client key; operator and legacy rollback keys stay private.
PostgreSQL/pgvector major-version or extension rollback requires database
restoration and reconciliation of writes made after the backup.

The container templates do not alter an existing embedding service. The tested
embedding stack uses TEI `1.9.4` with BGE-M3 revision
`5617a9f61b028005a4858fdac845db406aefb181` and 1024 dimensions; PostgreSQL uses
17.11 with pgvector 0.8.6. Set `MEM0_POSTGRES_IMAGE` to a verified immutable
image reference before upgrading an existing database.

## Extraction and reconciliation tuning

The Core server ships with built-in Round 2 precision defaults:

- `MEM0_LLM_TEMPERATURE` defaults to `0.0` for deterministic extraction and reconciliation.
- `DEFAULT_CONFIG["custom_instructions"]` filters transient process noise, preserves explicit dates/timestamps/versions, and captures verified assistant conclusions alongside user facts.
- `DEFAULT_CONFIG["custom_update_memory_prompt"]` enables Stage-2 memory reconciliation so completed, replaced, or updated facts `UPDATE` or `DELETE` obsolete intermediate entries instead of leaving stale states behind.

To customize prompts or temperature across container rebuilds without losing saved database model/embedder overrides:

- Set `MEM0_CUSTOM_INSTRUCTIONS_FILE_HOST` and/or `MEM0_CUSTOM_UPDATE_MEMORY_PROMPT_FILE_HOST` in `.env` to read-only host files (mounted at `/run/config/*.txt:ro`), or pass inline `MEM0_CUSTOM_INSTRUCTIONS` / `MEM0_CUSTOM_UPDATE_MEMORY_PROMPT` (and `MEM0_LLM_TEMPERATURE`) environment variables.
- Precedence is: non-empty `*_FILE` > non-empty inline env var > persisted DB overrides > built-in defaults. Empty env vars or `/dev/null` mounts fall through to the built-in defaults; set `"off"`, `"none"`, or `"disabled"` to explicitly turn off either prompt.

## Publishing the server image

In `SteinX/mem0`, publishing a GitHub Release with a version tag such as
`v2.2.1-steinx.1` enters the Release Router, which calls `Publish Mem0 Server
Image` with the original release context. It builds
the exact tagged commit and publishes `ghcr.io/steinx/mem0:<tag>` and a
`sha-<short-commit>` tag. Automatic stable releases update `latest` only when
their tag matches GitHub's latest stable Release after the immutable image has
been built and pushed, immediately before promoting its digest;
prereleases do not. Publication runs share one queue, preserving up to 100
pending runs and serializing updates across release tags. Saving a draft or
pushing a Git tag alone does not publish an image. The router remains the only
published-Release listener, and upstream package dispatch remains restricted
to `mem0ai/mem0`.

To retry publication without recreating a Release, run the workflow manually
from `main` and supply the existing Git tag:

```sh
gh workflow run publish-server-image.yml --repo SteinX/mem0 --ref main \
  -f image_tag=v2.2.1-steinx.1 -f push_latest=false
```

Set `push_latest=true` only when intentionally promoting a manual build.
The workflow checks the tag and release commit before obtaining GHCR credentials.
