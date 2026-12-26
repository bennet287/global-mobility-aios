# Deployment

Initial deployment target:

- Single VPS or local workstation
- Docker Compose
- Daily PostgreSQL backups with isolated restore verification
- Manual human approval for sensitive workflows

## Exact release identity before target-host acceptance

Production application images must be built from a clean Git checkout through the canonical helper.
Use Docker Compose with BuildKit and `additional_contexts` support. Both Compose profiles pass
`agents/role_cards` as the named `role_cards` build context for the shared API/worker image.
Rebuild that image after card changes; no host card mount is required.

```bash
python scripts/production_release_identity.py show --json
python scripts/production_release_identity.py build --env-file .env.production
```

The helper derives the exact 40-character Git commit and a deterministic SHA-256 fingerprint over the tracked production build/deployment inputs. Production Compose includes both in the API and web image tags and labels. A rebuild can reuse those tags and labels while changing the image bytes. The all-zero values in `.env.production.example` exist only for static Compose validation.

This release identity is necessary but not sufficient for canary or production acceptance. A target-host acceptance executor must still inspect the **running** container/image labels and compare them with the prepared deployment-acceptance run, observe migration/health/networking behavior, and record immutable receipts. A successful image build or matching label alone is not a deployment, rollback or production-readiness claim.

### Retain and verify application images

Before a rollout, identify the previously accepted release that can safely serve the forward schema and handle the failure being mitigated. Record its approval and compatibility review separately. For a first deployment without such a fallback, keep rollback readiness blocked. A passing PR or a CI fixture cannot supply this approval.

Use the trusted management helper separately for each clean release checkout with the exact locally built images. Set `RELEASE_ROOT` to that checkout and `PRIVATE_ARCHIVE` to a new file outside all checkouts on protected storage. Keep the two JSON results in a separate trusted record with the build provenance, platform, browser API origin and review decision.

```bash
python scripts/production_release_identity.py retain --release-root "$RELEASE_ROOT" --archive "$PRIVATE_ARCHIVE"
```

The command saves only the two named application images, checks their labels and Docker IDs before and after export, and publishes a private archive without overwriting an existing file. The result contains the commit, configuration fingerprint, API and web IDs and archive SHA-256. Treat the archive as sensitive and protect a separate copy from loss. Keep it out of Git and public artifacts. Plan separate retention for ingress, persistent data and host configuration.

Test a reload on a clean, isolated Docker daemon with a compatible platform before depending on the archive. Use the digest and IDs from the trusted record. Reject an untrusted source or any mismatch. Loading can replace existing tags, so keep it separate from a running deployment.

```bash
printf '%s  %s\n' "$ARCHIVE_SHA256" "$PRIVATE_ARCHIVE" | sha256sum --check --strict - &&
  docker image load --input "$PRIVATE_ARCHIVE" &&
  python scripts/production_release_identity.py verify-images --release-root "$RELEASE_ROOT" \
    --api-image-id "$API_IMAGE_ID" --web-image-id "$WEB_IMAGE_ID"
```

Repeat the read-only `verify-images` check on the intended host for each release. The API image also backs worker and beat. IDs here are Docker image IDs, not registry manifest digests. The CLI compares explicit values with local images. It does not authenticate the approval record, attest the build environment or authorize a deployment. Never derive expected IDs from the current tags at drill time.

### Phase 22 target-host foundation executor

The first target-host executor contract is deliberately fail-closed. It can establish a deterministic host fingerprint, verify that the four long-running application containers are running the exact prepared release/configuration identity, and persist immutable evidence for the six existing Phase 22 gates. **Foundation v1 cannot record a satisfied gate.** Every receipt it writes is `blocked`, `failed`, or `unknown`; there is no public receipt-write endpoint.

Before preparing the deployment-acceptance run on the same VPS, derive the host fingerprint:

```bash
python scripts/phase22_target_host_acceptance.py fingerprint --json
```

After the prepared run exists and the exact candidate images are running:

```bash
python scripts/phase22_target_host_acceptance.py record-foundation \
  --run-id <deployment-run-uuid> \
  --tenant-key default \
  --json
```

The command independently recomputes the host fingerprint and inspects the running API, web, worker and beat image labels. If either host identity or release identity differs from the prepared run, it exits without creating receipts. On an exact match it records six **blocked** receipts describing which gate-specific probes are still absent. The host fingerprint is a deterministic operational identity hash, not cryptographic remote attestation; the host operator remains inside the trust boundary. Because receipts are immutable per run/gate, a foundation run that records blocked receipts is not later upgraded in place to a passing canary; prepare a new run after satisfied-capable gate executors have been implemented.

### Phase 22 release/networking executor v2

After the signed external-network verifier workflow is operational on protected `main`, a **fresh** prepared deployment-acceptance run may exercise the satisfied-capable release/networking drill.

The executor must itself run from a clean trusted `main` management checkout. Keep two persistent, clean release checkouts on the target host:

- the exact candidate commit/configuration named by the prepared run;
- the exact rollback commit/configuration named by the prepared run.

Do not place `.env.production` inside either release checkout; pass its protected host path explicitly.

Before executing, both exact candidate and rollback API/web image tags must already exist locally with the canonical release labels. Supply the four IDs from the [separately reviewed records](#retain-and-verify-application-images). The executor does not build, load or pull images during the drill.

Run:

```bash
python scripts/phase22_target_host_acceptance.py record-release-networking \
  --run-id <fresh-deployment-run-uuid> \
  --tenant-key default \
  --external-network-envelope /secure/evidence/envelope.json \
  --env-file /secure/config/.env.production \
  --candidate-root /srv/aios/releases/<candidate-sha> \
  --rollback-root /srv/aios/releases/<rollback-sha> \
  --candidate-api-image-id "$CANDIDATE_API_IMAGE_ID" \
  --candidate-web-image-id "$CANDIDATE_WEB_IMAGE_ID" \
  --rollback-api-image-id "$ROLLBACK_API_IMAGE_ID" \
  --rollback-web-image-id "$ROLLBACK_WEB_IMAGE_ID" \
  --json
```

The v2 executor follows this sequence.

1. Verify the clean `main` management checkout, both release checkouts and their configuration fingerprints.
2. Validate the signed external-network manifest through the existing Phase 22 validator and require protected `refs/heads/main` verifier provenance.
3. Check the target host, the labels and IDs of both local image pairs, and the running candidate images against the supplied IDs.
4. Record PostgreSQL and Redis identities and start times. Restart the candidate applications and ingress, verify health and image identities, then capture the read-only database baseline.
5. Keep the candidate's forward schema. Never run rollback `api-migrate` or a schema downgrade.
6. Switch API, web, worker, beat and ingress in the same project. A temporary Compose override pins the four application services to Docker IDs.
7. Check rollback health, exact images, unchanged Alembic revision, model/schema compatibility and stable lead-row count.
8. Restore the exact candidate application images and ingress without running migrations. Repeat the health, identity, schema and data checks.
9. Wait for a newly transferred signed envelope whose observation started after restoration and verify the final public network.
10. Recheck the running candidate, retained tags and the original PostgreSQL and Redis containers and start times before recording success through the existing `release_networking` receipt.

A failed rollback is recorded as failed evidence after candidate restoration is proven. Unverified restoration stops without writing a receipt and requires operator intervention. The database retains the already applied forward schema throughout the drill. Both application switches disable builds, pulls and dependency recreation.

The initial envelope is preflight evidence only. After the executor reports the restoration timestamp on stderr, dispatch the protected verifier separately and atomically replace the envelope at the supplied path. Its signed observation must begin after that timestamp. The executor waits for at most `--timeout-seconds` (30–900 seconds) and fails closed on missing, stale or failed evidence. GitHub credentials and the signing private key remain off the target host.

A foundation-v1 `release_networking=blocked` receipt cannot be upgraded. Use a fresh prepared run because Phase 22 receipts are immutable per run/gate.

Even a satisfied `release_networking` receipt is **not** production authorization or GRSI promotion. The other five Phase 22 gates remain separately required.

### Phase 22 identity-boundaries executor

The identity executor uses the existing prepared run and immutable receipt owner. Run it from a clean trusted `main` management checkout on the target VPS, with the exact candidate checkout and running release, a fresh `identity_boundaries` gate, controlled bootstrap credentials and the intended HTTPS web/API origins. A previous foundation or failed identity receipt cannot be upgraded; prepare a fresh run for a retry.

The management process needs the existing API Python dependencies and a governed connection to the canonical deployment-acceptance database, plus read access to the configured host secret scopes and Docker. Keep connection credentials and configuration outside the clean release/management checkouts. Bootstrap material is resolved privately from the deployed file reference; do not put passwords or cookies in command arguments.

Install the repository's `apps/web/e2e` Node dependencies and its Playwright Chromium runtime as a separate management-tooling step. The probe does not install tooling, disable certificate validation, provision credentials, rotate secrets, change the deployed session TTL or alter the server clock. The browser uses actual ingress responses without fixture routing. Missing tooling or incompatible SameSite/CORS topology prevents satisfaction.

```bash
python scripts/phase22_identity_boundaries.py \
  --run-id <fresh-deployment-run-uuid> \
  --tenant-key default \
  --candidate-root /srv/aios/releases/<candidate-sha> \
  --secrets-root /etc/global-mobility-aios/runtime-secrets \
  --max-wait-seconds 28920
```

Choose an explicit wait budget that covers the unchanged deployed session TTL and probe overhead. The default session lifetime is eight hours; expiry proof genuinely waits for the issued session to expire. Keep the candidate and credentials stable for that observation. No partial receipt is upgraded after waiting.

The executor checks exact prepared run, host, checkout and running release identities before probing, then exercises real form login and the cockpit's compiled organization-activities request. It pairs authenticated access with anonymous, forged-header and signed restricted-role denials; checks cookie scope, flags and lifetime, approved/denied CORS, and default/invalid login rejection; observes real expiry and replays the original expired token alongside a fresh successful login. It also checks bounded deployed mount, read-denial, reference, environment, client-asset, rendered-page and interval-log surfaces. Final identity and configuration checks must still succeed before a satisfied receipt is written.

Credentials, signing material and cookies stay in private bounded execution memory, including browser-helper stdin. The probe exports no screenshots, traces, HAR or storage state. Persistent evidence contains fixed proof fields, surface-contract identifiers, counts, observation times and bounded failure identifiers. Finite literal scans do not establish universal secret absence: transformed values, unobserved logs and other surfaces remain outside the contract. The host operator and trusted management checkout remain inside the trust boundary; this is operational evidence, not remote attestation.

A nonzero exit indicates incomplete or failed proof. Read the canonical receipt status; an identity mismatch may stop without writing a receipt. Even a satisfied identity receipt proves neither independent per-user role assignment nor credential rotation, whole-product readiness, six-gate acceptance, canary qualification or GRSI promotion. The bootstrap holder currently selects a signed role. Paid autonomous execution remains off.


### Core-journey batch publication prerequisite

Both the JSON and HTML controlled-agent batch entry points now commit the complete batch of queued AgentRuns before publishing any worker task. A failed database commit publishes nothing. A broker error after commit leaves durable queued intent and propagates; it does not establish which tasks were delivered or executed. This is not atomic database/broker delivery, an outbox, or automatic replay. The actual web/worker journey still requires target-host proof.

### Core-journey source coverage foundation v1

The internal `project_core_journey_source_coverage` read helper validates the existing prepared run and human read context, then requires a clean candidate checkout at the exact prepared release and canonical configuration fingerprint. It reads bounded tracked Git blobs without importing candidate application code. The inventory includes API registration lineage and method/path pairs, nested routers and direct health registration, frontend page source, controlled agents and explicit aliases, and department runtime declarations. A versioned source-owned catalog annotates proposed probe families; an annotation is not an implemented or passing probe.

Use a trusted repository management checkout with Git and the existing API dependencies installed, and the repository root plus `apps/api` on `PYTHONPATH`. Supply the existing canonical database session and authenticated human command context:

```python
from pathlib import Path
from uuid import UUID
from app.services.production_core_journey_coverage import project_core_journey_source_coverage

report = project_core_journey_source_coverage(
    session, context,
    deployment_run_id=UUID("<prepared-run-id>"),
    candidate_root=Path("/srv/aios/releases/<candidate-sha>"),
)
```

This is a service read helper, not a public endpoint or operational gate executor. Pending caller state is not autoflushed. No Activity, receipt, migration or provider call is created. Candidate/configuration drift, invalid prepared lineage and resource bounds fail closed. Source and management-catalog fingerprints and registration aliases preserve the discovered inputs; unknown source forms and unmapped probe families remain explicit blockers. The finite scan permits 10,000 tree/inventory entries, 1 MiB per blob, 12 MiB of source, 8 KiB per metadata row and a 4 MiB report payload, with a 120-second source-inventory budget and 10-second Git command deadlines. Exceeding a bound rejects the projection rather than truncating it.

Every foundation result has `core_journey_status=blocked`, `core_journey_satisfied=false`, `receipt_written=false` and `live_observation=false`. Source inventory does not establish the deployed compiled frontend manifest, installed runtime profiles, promotion or actual capability behavior. A source-held department is not an observed denial. Real capability probes, scheduler dispatch provenance, governed allow/deny and restart durability are still required before a satisfied core receipt is justified. Disabled capability dispositions need observed governing configuration and enforcement; missing credentials or probes cannot substitute for that proof.

### Core-journey task correlation prerequisite

Organization scan and execution tasks now expose bounded transport observations. A successful scan pairs selected work IDs with the returned child task UUIDs in `transport_observation`; its compatibility `queued` count means publication calls returned, not worker execution. A publication failure remains a task failure and does not establish delivery of earlier or failed publications. The bounded `organization_scan_dispatch` log retains returned child IDs, the publication whose delivery is unknown and unattempted work IDs. Claimed work includes validated request, parent and root task UUIDs under `transport` in the existing `organization_work_execution_started` audit alongside its attempt number and execution token. Direct/eager execution or unavailable/malformed identifiers remain unknown. The existing attempt/output owners still establish work state; an identifier alone does not establish execution or authority.

The scheduler-only process logs `organization_scan_publication` after publication of `app.tasks.organization_tasks.scan_organization_work` returns. It requires no database or application credential access and excludes task bodies, arguments, arbitrary headers, connection details and exception text. Capture the observation from the actual beat container with independently checked host, exact release/configuration and container identity. A scheduler-only setting or caller-supplied parent/root ID does not authenticate beat origin; the callback proves neither broker confirmation nor worker consumption, cadence or restart durability. Both observations explicitly leave independent origin verification and delivery unverified; task results use the existing expiry, and log retention remains the operator's responsibility.

For a later real synthetic probe, create eligible internal work through the governed API and allow the actual scheduled scan to select it. Do not manually invoke `/execute`, enqueue the work or run a scan as a substitute for beat evidence. Correlate the captured beat publication task UUID with the worker scan observation and returned child UUID, then with the execution-started audit, attempt token and existing outputs. Missing links remain unknown and block acceptance. Preserve the observations privately with the independently verified deployment identity; no new receipt, public writer or scheduler authority is introduced here.

Before any synthetic controlled-agent probe, verify the actual API and worker settings leave `llm_provider` empty. A provider fallback can occur after a paid request and is not a no-paid-call guard. Paid provider execution remains off. Full promoted-capability coverage, governed allow/deny, durable state/audit after restart and all other independent gates are still required.

## Whole-product production acceptance

**Status: NOT YET VERIFIED ON A PRODUCTION HOST.** The workflow named `V12 Production Proof` is repository CI evidence: it checks code, isolated database contracts, builds and browser journeys, some of which use fixture API responses. It does not deploy the complete product to a VPS. A passing workflow must never be described as proof that AIOS is operating in production.

The intended first target is a single VPS running Docker Compose. Acceptance is tied to the exact deployed commit, concrete host and dated evidence. Run the following gates against the actual deployed services with synthetic cases and documents before admitting real client data or enabling consequential automation:

| Gate | Required evidence on the target VPS |
| --- | --- |
| Release and networking | Reproducible image/build identities and migrations at the deployed commit; HTTPS browser access to the web UI and API through the intended ingress; only intended ports externally reachable; startup, restart and rollback demonstrated. |
| Identity and boundaries | Real browser sign-in, session expiry, role denial, CORS and secure cookie behavior; disabled header-role bypass; no default credentials or secret values in client assets, logs or broadly shared container environments. |
| Core journey | A synthetic user/case follows the actual web → API → PostgreSQL → worker/beat → web path; durable state and audit evidence survive restart; an authorized and a denied action behave as governed. Test each promoted product capability through its real dependencies, recording unsupported or disabled capabilities explicitly. |
| Documents and integrations | Upload, configured scan policy, private encrypted object write, controlled read, expiry/revocation and deletion/retention against the real configured object store; verify official-source and provider integrations with actual endpoints and credentials where those capabilities are enabled. A consumer chat subscription is not an API credential. |
| Failure and recovery | Prove PostgreSQL backup and isolated restore from a real deployment backup, plus object-store backup and recovery for documents; exercise database, Redis, object-store, worker and external-provider outages, then confirm bounded failure behavior and recovery without silent loss or duplicate consequential action. |
| Operations | Observe real service health, logs, metrics/alerts, capacity and costs; test incident response, credential rotation/revocation, restore ownership and a dated recovery drill. Preserve human approval and authority gates; keep paid autonomous execution off until the monetary ceiling is genuinely enforceable. |

Record a pass/fail/blocked result and redacted evidence for each gate. A capability with missing external access, unavailable vendor billing evidence, or an unexercised recovery path stays **unverified/disabled**, even if its unit and CI tests pass. A failed gate blocks the production-ready claim; do not convert a fixture, static check, or local simulation into a live-host receipt.

### Current repository blockers (inspection at 2026-09-28, integration branch)

- The production profile now includes a Caddy ingress configuration for separate web/API hostnames, but no public certificate, HTTPS browser journey, DNS, host firewall or target-host networking proof exists. Direct web/API host ports are loopback diagnostics.
- API production startup requires external document storage: either a TLS MinIO/S3-compatible backend with non-default credentials, private bucket and SSE-S3, or the native OCI instance-principal backend with a private Standard bucket. Compose does not start that dependency. The example defaults to S3 and leaves backup/recovery declarations empty; the synthetic probe in `docs/DOCKER_PRODUCTION_PROFILE_V3_3.md` must be run on the target host, followed by separate privacy, backup/restore and document-journey proof.
- An optional OCI native Object Storage pilot path now uses instance-principal identity with a preprovisioned private Standard bucket, bypassing the unsupported S3 SSE-S3 and `GetBucketPolicy` calls. Its repository tests are code-level only. Target-host identity, bucket access, anonymous-read denial, encryption configuration, backup/recovery and document-journey proof remain blocked without an OCI instance; see the canonical production profile for the procedure.
- The existing `SecretsPort` resolves scoped production credential-directory mounts below `/run/secrets/aios`. Production Compose passes references rather than values for the database password, JWT signing, automation connector encryption and webhook authentication, optional MinIO access/secret keys, document-access token signing, and DeepSeek/Moonshot/Gemini provider keys. PostgreSQL reads the same database-password file via `POSTGRES_PASSWORD_FILE`; PostgreSQL and migration mount only `database`; API and worker mount their currently required shared scopes, and only API mounts `bootstrap`. Beat, web, ingress and Redis receive no AIOS credential-directory mount. Scope directories are read-only with host-path auto-creation disabled. Configured application references are authoritative and missing, empty, oversized, non-UTF-8, out-of-scope and symlink-escape files fail closed. API startup and a fail-closed worker-container preflight verify five mandatory shared refs plus both MinIO refs when that backend is selected. The canonical `Settings` access path re-resolves governed refs rather than caching or falling back to plaintext. JWT-file replacement invalidates sessions signed with the prior key; document-token replacement invalidates outstanding tokens; webhook verification observes replacement on the next request. Newly-created MinIO clients observe current credential files, while an already-created client retains its original credentials. LLM provider keys resolve through the same `SecretsPort` when provider clients are constructed. These rotation/revocation semantics still need target-host proof.
- Automation connector encryption has active and optional previous-key file references plus a production PostgreSQL maintenance command to check, atomically re-encrypt and verify every connector row under the active key. `docs/DOCKER_PRODUCTION_PROFILE_V3_3.md` owns its backup, service-quiescence and target-host procedure. No target-host rotation has been performed here; retain both keys until that proof passes. The API bootstrap admin password resolves from `bootstrap/admin_password` on each login; the worker receives no bootstrap mount or admin-password environment reference. Existing hosts must move the previous `auth/admin_password` file and update its reference without leaving a copy in shared `auth`, as specified in the production profile. Actual workload read denial still requires target-host proof. The database password is no longer in Compose environment metadata. A production connection probe and coordinated PostgreSQL role-password procedure now cover staged file verification, role change, client restart and old-password rejection, but neither has been performed on the target VPS. A general secrets-manager/workload-identity authority is also open. OpenBao remains a non-production pilot rather than a production authority.
- The existing PostgreSQL backup utility describes a real isolated restore, but its unit tests and the current workspace do not establish a dated restore on the target VPS. Object-store backup/recovery now has a provider-neutral verification contract in `docs/DOCUMENT_STORAGE_BACKUP_RECOVERY_V1.md`; it still needs a real provider backup restored to a separate target and a dated target-host evidence bundle.
- No production VPS, production configuration, or Docker engine is available in the current execution workspace. The host-level gates above cannot be marked passed here.

Resolve the deployment topology and these blockers in bounded implementation slices; then deploy a release candidate on the actual VPS and run the whole-product gate. Do not treat the eventual presence of an OpenBao server or a green CI run as a substitute for live end-to-end evidence.

PostgreSQL backup/recovery operations are defined in:

```text
docs/POSTGRES_BACKUP_RESTORE_V1.md
scripts/postgres_backup_restore.py
```

A production volume is not treated as a backup. Recovery confidence requires a manifested portable dump plus a successful restore into a fresh disposable PostgreSQL container with no network access and source/restored schema-metadata parity.

Later:

- Kubernetes
- CI/CD
- Multi-tenant architecture
- Secrets manager
- Managed Postgres/Object storage
