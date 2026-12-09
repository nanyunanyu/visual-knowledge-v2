# Visual Knowledge Workbench v2 (`visual-knowledge-v2`)

Production-grade multi-disciplinary visual knowledge collection, verification, AI vision generation/audit, and batch delivery workbench.

## Architecture

- **Web Workbench**: Vue 3 + TypeScript + Tailwind CSS v4 + Reka UI (`frontend/`)
- **Control Plane & API**: FastAPI + SQLAlchemy 2.0 + Alembic (`backend/app/`)
- **Database**: PostgreSQL 16 (3-layer domain model: `Site` / `SiteScope` ↔ `CollectionRun` ↔ `DeliveryBatch` / `ImageAsset` / `AssetAnnotation`)
- **Async Execution**: Redis 7.4 + Celery (3 isolated queues: `collection`, `vision`, `maintenance` + Celery Beat)
- **Script Isolation**: Dedicated `script-sandbox` container + `egress-proxy` (blocks private/loopback/metadata IPs, allows TCP 80/443 public egress only)
- **Object Storage**: `BlobStorage` abstraction (`STORAGE_BACKEND=local|s3`) with hash-bucketed local directories (`buckets/{sha256[:2]}/{sha256[2:4]}/{sha256}.{ext}`) and S3/MinIO support

## Quick Start (Docker Compose)

1. Copy configuration files:
   ```bash
   cp .env.example .env
   # Optional: copy compose.override.example.yaml compose.override.yaml for local mounts/overrides
   ```
2. Start the full stack (ports configured to avoid colliding with v1: UI `18081`, PostgreSQL `15433`, Redis `16379`):
   ```bash
   docker compose up -d --build
   ```
3. Run database migrations and sync repo-managed collectors:
   ```bash
   docker compose exec api alembic upgrade head
   docker compose exec api python -m app.commands.cli sync-collectors
   ```
4. Open `http://127.0.0.1:18081` (configure LLM / VLM providers in **Settings**).

## Production Server Deployment Notes

- **Optional password gate**: Set `AUTH_PASSWORD="your-strong-password"` in the Git-ignored `.env`. The workbench shows an in-page password dialog and protects API access with a signed, HttpOnly session cookie. Leave the setting empty to disable the gate. After changing the password, run `docker compose up -d --no-deps --build api frontend` to apply it.
- **Persistent Secrets**: Set `STORAGE_BACKEND` / environment config cleanly and persist `DATA_DIR/.secrets/provider.key` before configuring provider API keys.
- **Object Storage**: Set `STORAGE_BACKEND=s3`, `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, and `S3_SECRET_ACCESS_KEY` to store image blobs in S3/MinIO instead of local disk.
- **Queue Workers**: Scale `worker-collection` and `worker-vision` independently according to site crawling vs. VLM throughput needs.

## Migrating Data from v1 (`visual-knowledge-collection`)

Dry-run against a live v1 PostgreSQL instance (or SQLite file via `--from-sqlite`) and verify row counts without committing changes:

```bash
cd backend
python -m app.commands.cli migrate-v1 \
  --from-pg postgresql://workbench:workbench-local-dev@127.0.0.1:15432/visual_knowledge \
  --v1-secrets-dir /path/to/visual-knowledge-collection/data/.secrets \
  --image-mode in-place \
  --dry-run
```

Run the live migration (remove `--dry-run`, optionally pass `--v1-images-dir` with `--image-mode in-place|copy|hardlink` and `--verify-images`):

```bash
python -m app.commands.cli migrate-v1 \
  --from-pg postgresql://workbench:workbench-local-dev@127.0.0.1:15432/visual_knowledge \
  --v1-images-dir /path/to/vk-images \
  --v1-secrets-dir /path/to/visual-knowledge-collection/data/.secrets \
  --image-mode in-place
```

## Syncing Git-Managed Collectors

Collectors under `collectors/<slug>/` (`manifest.json` + `collect.py`) are versioned in git and synced into `sites`:

```bash
cd backend
python -m app.commands.cli sync-collectors
```

## Local Development & Tests

```bash
# Backend tests (requires PostgreSQL; default TEST_DATABASE_URL points to local port 15433)
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"
pytest

# Frontend build check
cd ../frontend
npm install
npm run build
```
