# PostgreSQL Backup + Isolated Restore v1

**Classification:** L SUPPORTING PARALLEL production foundation
**Status:** Isolated CI rehearsal available. Production recovery evidence remains pending.
**Acceptance effect:** does not seal L and does not replace the remaining professional-review, live-provider, provider-failure, or guarded fresh-retrieval evidence gates.

## Purpose

The production Docker profile stores canonical transactional state in PostgreSQL. A Docker volume is not a backup, and a successful `pg_dump` is not sufficient recovery proof by itself.

This capability therefore separates two operations:

1. create a portable PostgreSQL custom-format backup plus integrity manifest;
2. prove that exact manifested dump can be restored into a fresh, disposable, network-isolated PostgreSQL 16 container without touching the source database.

## Safety boundary

- The utility never runs `DROP DATABASE`, `DROP SCHEMA`, or `docker compose down -v` against the source stack.
- Restore verification targets only a newly created container named `gmai-restore-verify-*`.
- The restore container is created with Docker `--network none` and exposes no host port.
- Verification removes the disposable container and its anonymous data volume. A cleanup failure prevents a success receipt.
- Backup artifacts and verification receipts are written beneath `backups/` by default; that directory is ignored by Git.
- The integrity manifest contains database/user/schema metadata but never the PostgreSQL password.
- The disposable restore password is generated per run and is not written to the receipt.
- Restore verification requires the companion manifest. An unmanifested dump is not accepted as recovery proof.

## Prerequisites

The production PostgreSQL service must already be running for backup creation:

```powershell
docker compose --env-file .env.production -f docker-compose.prod.yml up -d postgres
```

Docker must also be able to run the configured restore image. The default matches the production major:

```text
postgres:16-alpine
```

## Create a backup

```powershell
python scripts/postgres_backup_restore.py backup
```

Default outputs:

```text
backups/postgres/gmai-postgres-<UTC_TIMESTAMP>-<ID>.dump
backups/postgres/gmai-postgres-<UTC_TIMESTAMP>-<ID>.manifest.json
```

Before and after `pg_dump`, the utility reads the source `alembic_version` and public-table count. If either changes while the backup is being created, the dump is rejected and removed rather than being represented as a stable schema snapshot.

The companion manifest records:

- schema version and UTC creation time;
- backup filename, format, SHA-256 digest, and byte size;
- source Compose service, database, and PostgreSQL user;
- source `alembic_version`;
- source public-table count.

Alternative locations can be supplied explicitly:

```powershell
python scripts/postgres_backup_restore.py backup `
  --compose-file docker-compose.prod.yml `
  --env-file .env.production `
  --output-dir D:\gmai-backups\postgres
```

## Verify an isolated restore

Use the exact dump produced above:

```powershell
python scripts/postgres_backup_restore.py verify-restore `
  --backup D:\gmai-backups\postgres\gmai-postgres-<UTC_TIMESTAMP>-<ID>.dump
```

Verification performs this bounded sequence:

```text
verify backup exists and is non-empty
→ require and validate companion manifest
→ recompute SHA-256 and verify byte size/format
→ create fresh postgres:16-alpine container with --network none
→ wait for PostgreSQL readiness through docker exec
→ copy exact dump into disposable container
→ pg_restore --exit-on-error
→ compare restored public-table count to source manifest
→ compare restored alembic_version to source manifest
→ remove disposable container
→ only then write restore-verification receipt
```

Each successful verification writes an immutable receipt next to the dump:

```text
<backup-stem>.restore-verification-<VERIFICATION_ID>.json
```

A new receipt is created for each successful verification rather than overwriting prior recovery evidence. A successful receipt records the verification ID and time, backup creation time and digest, configured restore image plus the concrete Docker image ID, network mode, source/restored public-table counts, source/restored Alembic versions, manifest verification, isolation assertion, and `restore_verified=true`.

## Failure semantics

The utility fails closed when:

- the production Compose or env file is missing;
- the source PostgreSQL container does not expose the expected database/user variables;
- the source or restored database lacks a single Alembic revision, or the source schema metadata changes during backup;
- `pg_dump` fails or creates an empty dump;
- the companion manifest is absent, malformed, or mismatches filename, format, size, or SHA-256;
- the disposable PostgreSQL container does not become ready;
- `pg_restore --exit-on-error` fails;
- restored public-table count differs from the source manifest;
- restored `alembic_version` differs from the source manifest;
- the concrete restore-container image ID cannot be read;
- cleanup of an otherwise-successful disposable restore container fails.

A failed `pg_dump` or unstable-schema backup removes its partial `.dump`. A failed restore does not produce a success receipt.

## Verification during development

Unit coverage lives in:

```text
apps/api/tests/test_postgres_backup_restore_script.py
```

The tests cover backup/manifest creation, partial cleanup, post-dump metadata failure cleanup, schema-change rejection, mandatory-manifest behavior, digest tamper detection, required source metadata, network-isolated restore flow, source/restored schema-metadata parity, immutable receipt metadata, failure cleanup, and receipt suppression when cleanup fails.

## Release rehearsal in V12

On pull requests into `main`, the V12 rollback and recovery job runs `apps/api/tests/test_release_rollback_rehearsal.py` on a disposable runner. It builds the exact PR head and a pinned ancestor with the existing release helper and verifies their image labels. The ancestor is a test fixture. It carries no production rollback approval and may share defects with the candidate.

The [rollback archive](../infrastructure/deployment/README.md#retain-and-verify-application-images) must work without the builder's cache. The job saves the two fixture images separately from the candidate, MinIO, PostgreSQL and Redis. Only the GitHub-hosted Linux runner starts a temporary second Docker engine. Its private network has no external connection. It uses a fresh data directory, a separate local socket and its own containerd store.

Before any import the test requires a different engine ID, the expected data root and zero images, containers and content blobs. It checks the rollback archive SHA-256, loads that archive first and verifies both image IDs and release labels. With pulls and networking disabled it runs Python against the API files and checks the web server entry point with Node. Only then does it verify and import the support archive. The entire service rehearsal runs on this second engine with the recorded application image IDs.

1. Start PostgreSQL 16 and Redis on an internal network. Migrate once to the candidate head and insert a synthetic lead, document and agent run.
2. Start the candidate API, web app, worker and scheduler. Check image identities, health or process status and database compatibility. Require a Celery ping and compare the installed Celery, Kombu and Redis client versions to each image's constraints.
3. Use the existing backup and restore functions. The test checks isolation and compares every field and relationship in the three restored rows. It also uses the restored document key to [recover the matching synthetic file](DOCUMENT_STORAGE_BACKUP_RECOVERY_V1.md#isolated-ci-rehearsal) before a database receipt can be issued.
4. Switch only the four application services to the ancestor, then return to the original candidate images even if the rollback check fails. Repeat the checks at each switch. The PostgreSQL and Redis containers must keep their identities and start times. The revision, linked records and a synthetic Redis key must remain unchanged.

After removing the test containers, the job checks the engine identity again, stops the temporary service and confirms the builder connection is restored. Only the two synthetic verification receipts are uploaded for seven days. The log ties the archive, dump and manifest digests to the tested commits and image IDs. Neither image archive is uploaded. Failure during verification or cleanup prevents receipt upload. The two engines share a disposable VM, so this does not establish off-host recovery or compatibility with a different platform.

Production still requires a separately approved rollback target, retained images, a representative protected backup and recovery verification under the [deployment procedure](../infrastructure/deployment/README.md). The rehearsal uses test settings. Ingress and recovery from an actual provider backup remain open. The job never issues operational gate receipts.

## Roadmap relationship

This closes an implementation gap in the L supporting production foundation. It does **not** advance the project to M and does **not** change the L acceptance boundary. L remains `IMPLEMENTED / ACCEPTANCE PENDING` until its external evidence requirements are satisfied.
