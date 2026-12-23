# Global Mobility AIOS — Project State

**Last reconciled:** 2026-12-23
**Integration branch:** `design/aios-v2-complete-redesign` (resolve its current SHA and PRs on GitHub).
**Programme:** Governed Recursive Self-Improvement (GRSI), with production operations and release evidence still outstanding.

## Current decision

**Next bounded review:** reconcile outstanding work and check the protected release path against the [verifier runbook](../docs/aios-v2/AIOS_V2_PHASE22_EXTERNAL_NETWORK_VERIFIER_RUNBOOK.md). At reconciliation the verifier workflow was present on integration but absent from `main`, the required trust ref. Recheck the live refs, environment restrictions, release and rollback identities before relying on it. Do not substitute a feature-branch run or change production settings.

The [roadmap §14](../docs/ROADMAP.md#14-immediate-order-of-work) owns scheduling, including the recorded Phase 21 priority and paused Phase 22 journey. The reviewed 122-tool REA candidate remains disabled. Catalog, custody and build evidence do not authorize execution.

## What is proven, and what remains open

- **Foundations:** Phase 13G Living HQ, RI.A1–RI.A8, Phase 14 native skills and Phase 15.1–15.4 lifecycle governance are sealed at their accepted scopes. Legacy retirement and final product acceptance do not follow. Regulatory machine publication and recovery remain off.
- **Runtime and security:** Phase 16 has metering, deterministic failure classification, bounded retry, timeout, cancellation, reconciliation and provider-attempt accounting. A cooperative timeout or cancellation is not a worker kill. Request-local completion evidence covers the in-house consultant and business advisory only; age alone cannot settle other unknown attempts. Phase 17A–P closes specific boundaries, not all provenance, adversarial, incident-response or tool-authorization gaps.
- **Governance and learning:** Phase 18A–F traceability is not certification. Phase 19 competency, verified outcomes and attributable economic value remain incomplete. Phase 20 autonomy must be earned per capability. GRSI.A–D cover owner audit, candidate lineage, independent evaluation and cross-team review. GRSI.E has shadow and dependency-admission support, not a proven canary. GRSI.F–H remain open.
- **Production:** Phase 22 is not accepted. The shared API/worker image includes the registered prompts. Only two of six gates have executors that can record satisfaction. CI, source inventory, queued intent and task IDs are not live receipts. Host identity controls, end-to-end synthetic behavior, restart durability and the full exact-release bundle still need operational proof. Follow the [deployment procedure](../infrastructure/deployment/README.md).

See the [dated completeness review](../docs/aios-v2/AIOS_V2_PHASE_COMPLETENESS_REVIEW_2026-10-04.md) for historical scope and the [roadmap](../docs/ROADMAP.md) for current requirements.

## Canonical boundaries

- `CONTROLLED_AGENT_REGISTRY` defines implementations; `OrganizationAgent` owns durable identity and lifecycle; `AgentRun` owns execution history. Lifecycle transitions do not grant rights or start work.
- `OrganizationPosition` defines role and authority; `OrganizationSkill` and `OrganizationPositionSkill` define capability eligibility. Work-item assignment, earned autonomy, permissions, credentials and runtime access remain separate. Use existing decision and `AuditLog` evidence where applicable.
- `ProviderCallAttempt` records attempts; `ProviderCallAllocation` governs optional call capacity. Token caps, a recorded monetary allocation and estimated costs are not actual spend. Externally supplied authority references are not independent authorization proof. Require matched itemized billing, verified paid-tool charges and a pre-call monetary ceiling before claiming hard budget enforcement. Keep unknown costs unattributed.
- Reuse the prepared deployment run and immutable gate receipts. No second lifecycle, cost, improvement or deployment truth store.

## Permanent project laws relevant to the active programme

- Canonical truth changes require evidence stronger than the proposing AI.
- Memory is not truth; conversation is not authority; telemetry is not canonical organization state.
- Capability != authority; authority != autonomy; autonomy != risk.
- Prefer deterministic logic around model reasoning.
- External side effects require explicit authority, idempotency, and reconciliation.
- Reuse canonical state before introducing another table/model/store.
- Failure classification before retry.
- Human attention is a scarce organizational resource.
- Durability and control cost must be proportional to consequence.

## State-document rule

Do not add historical proof logs, universal read orders, repository mechanics, or duplicate architecture to this file. After a sealed implementation slice, update only the programme facts that materially changed and the next bounded slice. GitHub owns exact current branch/PR/workflow state; `docs/ROADMAP.md` owns remaining programme order; `agents/SESSION_HANDOFF.md` remains only the minimal recovery pointer.
