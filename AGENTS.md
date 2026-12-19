# AGENTS.md — Gravity Ingestion Assessment

## Objective and source of truth

Build and deploy the Innovaccer Stage 2 service using Python, Django, Django REST Framework and PostgreSQL. Read the official Stage 2 brief, supplied metadata.json, and Gravity_Stage_2_Implementation_Spec.md before changing code. The official brief and confirmed stakeholder requirements take precedence over proposed assumptions in our design documents.

Complete required features first: idempotent member/claim ingest, member lookup by mbr_id, care-manager search, prioritized worklist, outcome persistence, contact eligibility, tenant isolation, health/readiness endpoints, aggregate-only status view, Dockerfile, README, tests, public repository with incremental commits, and a seeded deployed service. No additional frontend. Live scheduling and production load testing are deferred.

## Working method

- Inspect the existing project before creating files or installing packages. Preserve unrelated code and settings.
- Work in small, testable phases: setup/models, ingest/merge, secure APIs/worklist, outcomes, tests, deployment.
- Keep views and serializers thin; put domain logic in small service functions. Use Django ORM and database constraints; justify raw SQL or extra dependencies.
- Prefer a modular monolith. Do not add Kafka, Celery, Redis, Kubernetes or ML matching merely for the assignment. Describe production queue/backpressure, retries, dead-lettering and PostgreSQL scaling in the architecture note.
- Make practical assumptions only where the brief delegates decisions. Record them. Ask only when an ambiguity materially changes correctness or security.
- Run relevant tests after each phase and report actual results, changed files and limitations. Never claim unexecuted tests or performance guarantees.
- Make genuine small Git commits after verified milestones with user authorization. Never fabricate commit history or expose secrets. Ask before creating billable resources, pushing public code or deploying externally.

## Privacy and security — mandatory

- Treat every assessment member/export record as PHI, despite synthetic data. Do not print raw records in terminal output, prompts, logs, errors, screenshots, tracing, browser console or debug pages.
- Keep supplied exports and database files in a private Git-ignored and Docker-ignored directory. Never commit actual source exports, member identifiers, credentials, tokens, .env or database dumps. Check staged files before each commit. Use independently invented test fixtures.
- Authenticate sensitive endpoints and enforce role and tenant/assignment scoping on reads and writes, including identity lookup, ingestion, worklist, audit and outcomes. Derive tenant from authenticated context, not request parameters.
- Use explicit response field allowlists, especially for agents. Use POST bodies for sensitive identifiers and filters, not URLs/query strings. Do not log request/response bodies.
- Use sanitized error codes, generated correlation IDs and aggregate counts only in ordinary logs. Protect audit/raw/quarantine tables. Set no-store for PHI responses. Disable debug in deployed settings. Use environment secrets, HTTPS and safe session controls for shared workstations.
- Keep health and readiness responses non-sensitive. Require authorization for the aggregate status view. Never send actual outreach communications.

## Ingestion and data integrity

- Read the actual JSON envelopes: members use data arrays in three pages; claims use a data array. Validate against metadata and actual field shapes. Do not invent absent fields.
- The actual export supplies mbr_id, not MBI/full DOB/address. Use tenant/source/mbr_id as a stable source identity. Do not perform speculative demographic merges.
- Retain original source records and field-level provenance. Quarantine invalid/ambiguous rows with controlled reasons; process valid rows and reconcile all dispositions.
- Normalize aware last_contact_at to UTC; compare event time, not arrival order. Merge non-null fields under documented rules with field provenance. Preserve older non-null values where newer data is missing. Never treat False or zero as null. Handle equal timestamps deterministically and audit conflicts; do not clear consent or deceased restrictions based on stale/ambiguous evidence.
- Use database uniqueness constraints, atomic transactions and a consistent row-locking/conflict-retry protocol. File hashes alone are insufficient. Handle concurrent inserts safely.
- Deduplicate original member records, historical contact events and claims using stable IDs where available, deterministic canonical fingerprints otherwise. Never count an event again on replay. Document indistinguishable-event/cross-feed limitations and review suspected collisions.
- Persist local outcomes with stable request idempotency keys, same-key/different-payload conflict handling and atomic latest-contact projection. A retry of an already committed event has no new effect. Preserve distinct late outcomes without overwriting newer contact state.
- Never delete members merely because they disappear from an export. Do not infer EED/BCS-E closure from claims without supplied qualifying rules.

## Worklist and application behavior

- Centralize eligibility logic. Honor do_not_contact regardless of channel flags. Exclude or clearly flag pending/deceased, unavailable or unverified destination, lack of permitted channel, and missing open gaps for outreach. Treat wrong_number conservatively until verified; document this assumption.
- Proposed priority: risk tier descending (assume higher number = higher risk), open gap count descending, never contacted first, oldest contact first, stable ID tie-breaker. Follow any exact ranking requirements in the official brief.
- Limit list/page sizes. Use indexed tenant-scoped lookups. Target production p95 under 200 ms and ongoing freshness within 15 minutes, but do not claim achievement without measurement.

## Testing and delivery

- Test first ingest, replay across pages/files, UTC offsets, late records, nulls, deterministic ties, unique constraints, concurrency using PostgreSQL, rollback, quarantine accounting, claims, contact eligibility, manager scope, cross-tenant denial, outcome idempotency, PHI-safe logs and health/readiness.
- Expected base dataset: 112 distinct members and 4 claims; 89 historical contact observations if modeled as proposed. Verify these counts locally without printing records. Repeated seed must preserve logical counts.
- Provide reproducible setup/seed commands, environment-variable names (not values), migrations, Gunicorn/Docker startup, tests, and secure reviewer access instructions in README.
- Public repo must not contain supplied exports. Seed the deployed database privately or through an authorized ingestion interface. Verify deployed HTTPS URL, readiness, persistence and authentication before submission.
- Include an architecture note of at most 300 words and an accurate AI-usage note of at most 150 words in README. Explain assumptions, actual data issues, cuts, test results and unresolved risks.
