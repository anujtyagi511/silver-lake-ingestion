# Gravity Stage 2 — Final Implementation Specification for Codex

**Assessment:** Innovaccer SDE-III Backend (Data Platform)  
**Target:** Django + Django REST Framework + PostgreSQL  
**Time budget:** 140 minutes  
**Precedence:** The official Stage 2 brief and metadata override the earlier production guide. This specification is a recommendation based on the actual files, not an official rubric. Use the real schema locally; never print, log, commit, or send identifiable rows to AI tools. All examples below are generated placeholders, not source records.

## 1. Deliverables

- Deployed HTTPS URL, already seeded from all three member pages and recent claims.
- Public Git repository with genuine incremental commits; no source exports, identifiers, secrets, databases or dumps committed.
- Core APIs: ingest, lookup by mbr_id, search filtered by care manager, prioritized worklist per care manager, persist contact outcome.
- Idempotent replay, tenant-scoped model and APIs, exclusion or clear marking of members unsafe to contact.
- GET /healthz and /readyz, structured PHI-free logs, Dockerfile.
- Minimal authenticated status view with counts and last ingest; no worklist frontend.
- README: run instructions, assumptions, data findings, cuts, executed tests, AI-use note (<=150 words).
- Architecture note <=300 words: 5M records/tenant, queues/backpressure, retries, DLQ, PostgreSQL indexing or partitioning, and trade-offs.
- Stretch: metrics, dead-letter handling, merge/outcome audit; Kubernetes optional. Stage 1 requires provenance and accountable quarantine, so implement compact DB-backed audit/quarantine even if full operational tooling is deferred.

## 2. Actual source schema and aggregate analysis

### Member exports

Each file is an object with keys:

```text
snapshot_date, page, page_size, total_pages, next_page, data
```

data is an array. Page sizes: 50, 50, 12. All pages share one snapshot date. No duplicate mbr_id values occur in the supplied pages.

| Member field | Observed JSON type | Implementation |
|---|---|---|
| mbr_id | string | Required, source-scoped identity |
| first_name | string | Preserve display value; PHI |
| last_name | string | Preserve display value; PHI |
| birth_year | integer | Partial DOB only; validate plausible year |
| sex | string | Observed F/M |
| phone | string | PHI; one blank observed |
| preferred_language | string | Preserve known source code |
| risk_tier | integer | Observed 1–4; assume 4 is highest unless metadata states otherwise |
| open_gaps | array of codes | Observed EED and BCS-E; normalize to unique sorted codes |
| care_manager | string | Assignment; do not expose names in operational logs |
| last_contact_at | string or null | Most recent logged outreach event; normalize timezone to UTC |
| last_contact_outcome | string or null | Observed no_answer, wrong_number, voicemail, reached |
| contact_prefs | object | Boolean do_not_contact, phone, sms |
| enrollment_status | string | active, pending, deceased |

Metadata also states opted-out members must not be contacted and outcomes must be persisted by our service.

### Claims

Each file contains an object with data array. Row fields: mbr_id, code, note, received_date, service_date (all strings). Dates should be parsed according to actual format. All 4 claims reference existing member IDs. Observed codes FLU (2), A1C-LAB (1), AWV (1). None is an explicit supplied EED or BCS-E closure rule. Preserve claims as evidence; do not infer closure from notes or guess procedure-code mappings.

### Dataset findings

| Check | Result |
|---|---:|
| Total member rows / distinct mbr_id | 112 / 112 |
| Active / pending / deceased | 107 / 2 / 3 |
| Care managers (distinct) | 6 |
| Opt-outs | 16 |
| Missing contact time/outcome | 23 |
| Non-null contact time/outcome | 89 |
| UTC offsets: UTC / -05:00 / -06:00 | 67 / 11 / 11 |
| EED / BCS-E gaps | 71 / 56 |
| No open gap | 0 |
| Blank phone | 1 |
| Claims / matched claims | 4 / 4 |
| Stable outcome IDs, claim IDs, MBI, full DOB, address | Not present |

Based on proposed screening criteria: 90 members are active, non-opted-out, have a permitted phone/SMS channel and nonblank phone, and all 90 have an open gap. Twenty of those have a last outcome of wrong_number. If wrong_number is conservatively blocked for both channels until number verification, 70 remain eligible across all managers. These are computed expectations for this proposed policy, not official required worklist counts.

## 3. Architecture

```mermaid
flowchart TD
  A[JSON member pages and recent claims] --> B[Authenticated ingest / management command]
  B --> C[Parse and validate]
  C --> D[Transaction per record]
  C --> Q[Quarantine with safe reason]
  D --> E[Source receipts and dedupe]
  E --> F[Golden member and field provenance]
  E --> G[Distinct contact events and claims]
  F --> H[DRF tenant and role checks]
  G --> H
  H --> I[Lookup / search / worklist / outcomes]
  D --> J[Run metrics and last ingest]
```

A single modular backend and one PostgreSQL database. No broker/scheduler in first delivery; use service-layer functions with management command for seeding and an authenticated JSON ingest API. Keep Django views thin.

## 4. Data model and constraints

| Model | Essential fields / constraints |
|---|---|
| Tenant | UUID, slug unique; seed one tenant |
| Principal/Access | authenticated user, tenant, role, optional authorized care-manager assignment |
| IngestionRun | tenant, source, started_at, finished_at, status, received, applied, duplicate, stale, quarantined, safe correlation UUID |
| SourceRecord | tenant, source, record_type, canonical fingerprint, original JSON payload, snapshot_date, received_at, status; unique tenant/source/type/fingerprint |
| GoldenMember | tenant, source namespace, mbr_id, internal UUID, source member fields, normalized last_contact_at, gap_count, field provenance JSON or child rows; unique tenant/source/mbr_id |
| ContactOutcome | tenant, member, occurred_at UTC, outcome, actor/care_manager where known, channel where known, origin, dedupe key; unique tenant + stable event key within its namespace |
| Claim | tenant, member, code, service_date, received_date, protected note, fingerprint; unique tenant/source/fingerprint |
| Quarantine | tenant, run/source reference, reason code, review status |
| MergeAudit (compact) | tenant, member, winning source/event reference, changed fields, timestamps, reason; stable decision/event key |

Indexes: tenant/source/mbr_id exact lookup; tenant/care_manager/enrollment_status for searches; tenant/care_manager with worklist sort/filter columns when supported by query plans; contact outcomes by tenant/member/event time. All related objects must share tenant. Derive tenant and allowed care manager from authentication, not untrusted body. Use a single source namespace for Northstar; if adding more sources later, introduce explicit cross-source mappings and conservative identity review.

Store original parsed records securely, not in ordinary logs. For raw rows without identifiers use controlled record/file error references. Do not use full names or phone numbers as keys or logs.

## 5. Ingestion, merging and replay

1. Validate top-level envelope and page metadata; malformed envelope fails the run.
2. Restrict write endpoint to authorized ingestion role; enforce bounded size and JSON/multipart input contract (recommend JSON envelope plus fixed record type).
3. Resolve supplied source and tenant from trusted configuration. Use actual mbr_id for exact same-source lookup; no fuzzy matching due to missing MBI/DOB/address.
4. Validate each row; normalize contact timestamp to aware UTC, validate birth_year, enums, boolean preferences, gap arrays and required keys. Missing contact timestamp/outcome together is valid. Invalid rows quarantine individually.
5. Canonical fingerprint of record type, tenant/source, snapshot date (when applicable) and canonical typed content. Do not include page number, filename or ingestion arrival time. Prefer stable IDs where future feeds provide them.
6. In transaction: insert/reserve source receipt, lock existing member, check event key, apply merge, store provenance and audit. Unique constraints enforce replay safety and concurrent creation. If duplicate insert races, catch outside savepoint and re-read. Do not advance a run/checkpoint on failed durable writes.
7. Merge mutable member fields by last_contact_at normalized to UTC, field-by-field, latest non-null wins as kickoff agreed. Missing contact time is weaker than known contact time; use snapshot_date as deterministic fallback for initial missing-contact rows and document policy. Explicitly distinguish source snapshot fields from local contact outcomes so an old export cannot overwrite a locally recorded newer outcome.
8. Ties: identical values no change; equal time differing values record conflict and use a stable source-content fingerprint as provisional tie-breaker for eligible non-safety fields, not arrival order. Protect opt-out and deceased flags conservatively: any conflicting positive do_not_contact or deceased evidence blocks outreach pending authorized correction. Do not silently clear a restriction just because a later contact event arrives. For consent/enrollment corrections use authoritative snapshot metadata, explicit verified correction/manual review, and document the policy. Do not incorrectly interpret a newer contact timestamp as proof of renewed consent.
9. Preserve latest non-null preference values without treating False as null. Distinguish explicit empty open_gaps array (source says none open) from missing/null.
10. Initial import may create one historical contact outcome per member with both timestamp and outcome. Stable fingerprint from tenant, source, member, UTC timestamp, outcome and available actor/channel fields. Here no outcome ID or channel is supplied; care_manager is assignment not necessarily historical actor, so do not claim it identifies the actual contactor. Count only distinct events represented by the data, not a full historical outreach count.
11. On claim ingestion, dedupe exact canonical claim content. Distinct otherwise indistinguishable claims cannot be reliably distinguished; document limitation. Keep unmatched claims in review. Preserve worklist open_gaps because no qualifying closure mapping is supplied.
12. Run counts must account for every row. Replay may create a new run/receipt count but not new logical members, contact events, claims, or duplicate value-change audits. Reprocessing invalid rows is traceable and bounded.
13. Never delete a member because absent from subsequent page/export.
14. Secure source files outside Git/Docker context. Add management command that accepts files and trusted tenant/source, run against deployed database privately. Do not upload source JSON to a public repository.

Expected after initial successful load: 112 golden members, 4 claims, 89 historical contact-event observations if modeled as proposed. Replaying all files: unchanged logical counts. These are expected results, not tests already performed on an implementation.

## 6. Worklist and contact safety

One shared eligibility function used for all worklist/lookup/search flags and outcome-writing policies.

Proposed policy:
- Must be active. Pending/deceased blocked.
- do_not_contact must be explicitly false; unknown/contradictory consent blocks.
- At least one communication channel explicitly allowed and its corresponding destination available. Current data has only phone as phone/SMS destination.
- Missing/blank phone blocks phone/SMS.
- Previous wrong_number blocks both channels using that destination until verified (conservative assumption).
- Require nonempty open_gaps for care-gap outreach.
- Confirm caller is authorized for assigned manager and tenant.
- Search/lookup may include blocked members for authorized care coordination, with eligible_for_outreach false and safe reason codes. Prioritized worklist excludes them.
- Do not actually send messages or call anyone; only record outcomes.

Proposed deterministic priority, because exact scoring was not specified:

1. Risk tier descending (assume 4 highest).
2. Number of open gaps descending.
3. Never-contacted first, then oldest contact first.
4. Stable mbr_id or canonical UUID ascending as final tie.

Do not claim clinical validity of ranking; document business assumption, keep it easy to change, use tests. If actual instructions define ranking, follow those instead. Use page size limits, e.g. default 50/max 100. Return only needed fields. Do not embed member identifiers in URLs.

## 7. API contract

All member-bearing endpoints authenticate. Use POST bodies for identifiers and sensitive filters; never put member or manager identifiers/names in URLs or query strings. API paths below are proposed unless exact names mandated.

| Method | Path | Input | Output |
|---|---|---|---|
| POST | /api/v1/ingest/ | JSON, record_type, export envelope; tenant/source from authorized context | Run ID and aggregate counts |
| POST | /api/v1/members/lookup/ | mbr_id | authorized golden record with eligibility flags |
| POST | /api/v1/members/search/ | care_manager, optional page/page_size in body | tenant/assignment-scoped results and paging |
| POST | /api/v1/worklist/ | care_manager, page/page_size | eligible prioritized members, allowed fields and reasons |
| POST | /api/v1/outcomes/ | mbr_id, outcome, occurred_at, channel if known, stable Idempotency-Key header | persisted outcome/status |
| GET | /healthz | none | HTTP 200 if process alive, no PHI |
| GET | /readyz | none | HTTP 200 only when DB reachable and application ready; otherwise 503 |
| GET | /status/ | authorized | counts, last ingest status/time, no member payloads |

Authorization:
- Operator: ingest/status. Care manager: own assigned members (or explicit authorized scope), search/worklist/outcome.
- Agent: narrow response serializer for purpose and authorized scope; Stage 3 may change exact fields.
- Use Django/DRF authentication with securely provisioned reviewer credentials; no hardcoded tokens, no default public write access. For shared workstations use no-store, secure session settings, CSRF for session auth, logout/idle timeout where applicable. Disable browsable API if not needed; never console-log PHI.
- Validate count filters, role and object permissions at service boundaries.
- Generic 400 errors, 401/403 authorization errors, scoped not-found, 409 idempotency conflict. Do not echo raw sensitive fields in errors.
- POST outcomes: require unique client event/idempotency key scoped by tenant and principal/endpoint; stable same key same canonical payload returns original logical outcome; same key different payload → 409. A retry must consult completed idempotency result before current eligibility check so a later state change does not erase the prior committed result.
- Derive actor from authentication. Validate outcome enums from metadata/observed values and documented supported local values, timezone-aware occurred_at, tenant/assignment, channel permission. Recheck current eligibility before new normal writes; no actual outreach action.
- Store outcome and update latest-contact projection in one transaction. A late, distinct event is stored but must not roll back latest-contact fields. Equal timestamps use deterministic policy and review. Local events with different stable request IDs can be distinct; cross-origin copies without shared IDs are inherently uncertain and should be reviewed rather than silently inflating counts.
- Response headers for sensitive endpoints: Cache-Control: no-store. No request or response body logging.

## 8. Required tests

Use independently invented records; do not use actual attached records as public test fixtures. PostgreSQL-backed transaction tests for locking/uniqueness. Unit tests can use pure functions. Run real tests and report results.

| ID | Scenario | Expected |
|---|---|---|
| T01 | Valid page with 2 records | Two golden records |
| T02 | Replay entire page | Logical counts unchanged |
| T03 | Same record in different files | No duplicate members/outcomes |
| T04 | Same ID new event with changed attributes | One member, new appropriate field values |
| T05 | Older event arrives later | Older values cannot replace newer winners |
| T06 | Offset timestamps representing different instants | Correct UTC order |
| T07 | Equivalent timestamps/offsets | Same canonical event; no duplicate |
| T08 | Null contact timestamp/outcome | Valid never-contacted member |
| T09 | New null vs previous non-null field | Preserve prior field |
| T10 | Equal-time different values | Deterministic winner plus conflict evidence |
| T11 | Duplicate file reordered | Same logical result |
| T12 | Invalid row with valid neighbor | Process good, quarantine bad, count accounted |
| T13 | Malformed JSON | Safe failed run |
| T14 | Retry after transactional error | No partial member/event/provenance changes |
| T15 | Concurrent same member insertion | Single canonical member |
| T16 | Same mbr_id across tenants | Isolated records |
| T17 | Cross-tenant lookups/search/outcome | Denied/no disclosure |
| T18 | Unauthorized care-manager filter | Denied |
| T19 | Lookup member with consent disabled | Clearly flagged |
| T20 | Worklist excludes do_not_contact | None present, even if channel flags true |
| T21 | Worklist excludes pending/deceased | None present |
| T22 | No allowed contact channel/blank phone | Excluded |
| T23 | Wrong number | Excluded under proposed policy |
| T24 | No open gaps | Excluded from outreach worklist |
| T25 | Worklist priority ties | Deterministic documented ranking |
| T26 | Newly persisted outcome | Read projection updated and one outcome row |
| T27 | Outcome same idempotency key + same payload | No second event |
| T28 | Same key + different payload | 409 |
| T29 | Same key replay after eligibility changes | Original outcome returned, no new event |
| T30 | Distinct older outcome | Stored, latest projection unchanged |
| T31 | Two legitimate distinct outcomes same minute | Persist separately with distinct keys |
| T32 | Repeat claim import | Claim count unchanged |
| T33 | Claim references missing member | Quarantine/pending |
| T34 | Unrelated claim code | No unsupported gap closure |
| T35 | Member missing from subsequent export | Retained |
| T36 | Field provenance/audit saved with winning value | Atomic, traceable |
| T37 | Access audit/raw/quarantine as agent | Denied |
| T38 | Search and lookup responses | Minimal field allowlist, no-store |
| T39 | Application log capture on invalid sentinel record | No PHI |
| T40 | Healthz and readyz | Live 200; DB failure readiness 503 |
| T41 | Authorized status view | Counts and last ingest only |
| T42 | First seeding actual local exports | 112 distinct members, 4 claims; 89 historical observations if implemented |
| T43 | Seed actual exports twice locally | Unchanged business counts; no PHI output |
| T44 | Fresh container and DB migration | App starts successfully |
| T45 | Deployed unauthorized access and authorized smoke test | Denied/works as appropriate, sanitized logs |

## 9. Architecture note draft (under 300 words; update to reflect actual implementation)

At production scale, I would retain a relational modular service, separate ingestion workers from lookup traffic, and process bounded source pages through a durable queue. Initial backfill is outside the 15-minute ongoing freshness target. At 50 records/page and 5 requests/second per credential, a full 5M-record pass requires 100,000 requests and at least 5h33m; incremental change tokens or modification-time polling are required for timely updates. Snapshot-only feeds need upstream changes or additional permitted capacity.

Run a scheduler per feed with durable checkpoints and a shared credential-level rate limiter. Partition queue work by tenant/source or canonical member as appropriate; use bounded worker concurrency, bounded prefetch, queue-depth/lag-based backpressure and separate backfill priority. Consumers acknowledge only after durable transactional persistence. Apply exponential backoff with jitter for transient errors and honor Retry-After; exhausted retries or invalid/ambiguous messages go to a protected dead-letter/review store. Replays remain safe through tenant-scoped unique event keys, deterministic UTC-based merge and atomic provenance writes.

PostgreSQL supports transactional consistency and indexed tenant/member lookups. Composite indexes on tenant/source/mbr_id and tenant/care_manager serve read paths; partition large append-only source, event and audit tables by time or tenant strategy only after measuring growth, maintaining identity uniqueness separately from partitioned history. It trades horizontal write scalability and effortless cross-region distribution for strong consistency and operational simplicity; hot tenants and index/storage growth require monitoring. Track freshness, quarantine spikes and lookup p95. Validate the sub-200ms lookup target under realistic concurrency before making an SLA claim.

## 10. Deployment and commit milestones

Use actual incremental commits as implementation progresses, not fabricated backdated commits.

| Minute | Milestone/commit |
|---|---|
| 0–10 | Read brief, schema, set up project: chore: bootstrap project |
| 10–30 | DB models/migrations/auth/health skeleton: feat: add tenant-scoped persistence |
| 30–55 | Member/claims parsing and replay/merge: feat: implement idempotent ingestion |
| 55–80 | Lookup/search/worklist/safety: feat: add scoped member and worklist APIs |
| 80–100 | Outcome writes/idempotency/audit: feat: persist outreach outcomes |
| 100–120 | Tests and fixes: test: cover replays, privacy and ordering |
| 120–135 | Docker/README/deploy/private seed: chore: prepare deployment and docs |
| 135–140 | Smoke test, verify public repo and URL, submit |

Deploy minimal app early if possible. Use Railway or another approved host with managed PostgreSQL. Store secrets in environment variables; bind Gunicorn to runtime PORT. Run migrations once per deployment. Configure health/readiness paths. Transfer assessment exports directly to an authenticated service or private host execution; never place them in public Git or image. Verify persistent DB after restart, actual URL, 112/4 expected counts, auth and replay. No PHI in logs, URLs, proxy traces or error messages.

## 11. README checklist

- Project overview and decisions.
- Setup, dependencies, environment variables (names only) and migrations.
- Secure seed steps and endpoint examples with invented identifiers.
- How reviewer obtains scoped credentials securely, no public secrets.
- Actual aggregate data findings from section 2.
- Eligibility and priority assumptions, tie/null policies, identity limitations, claims rules, idempotency guarantees/limits.
- Test command and actual results (do not claim tests passed unless run).
- Production architecture note <=300 words.
- Cuts: live scheduling, distributed queue/DLQ operations, load test, ML matching, frontend, Kubernetes unless completed; distinguish mandatory DB quarantine/audit from production infrastructure.
- AI-usage note <=150 words; accurately describe actual AI assistance, including Stage 1 clarification, file schema/aggregate analysis, drafting and code/test assistance as applicable. Do not claim manual verification that did not occur.

## 12. First Codex prompt

Read this specification and the supplied Stage 2 brief. Inspect only sanitized schema summaries and test locally against the supplied JSON files without exposing any record to AI output, logs, Git, Docker context or public assets. Follow the actual data fields, not hypothetical old ones. Build the modular Django/DRF/PostgreSQL MVP in commit-sized phases. Prioritize secure tenant-scoped ingest, member lookup, manager search, prioritized safe worklist, outcome persistence, replay safety, health and readiness, status view, tests and deployment. Do not invent clinical closure rules or add an unnecessary frontend. Use independently invented fixtures, execute targeted tests after each phase, and report actual results/limitations. Keep the repository public but sensitive data and credentials private. Ask before paid resource creation or external deployment. Document genuine AI use and architecture trade-offs.

---

This file is a design/build plan, not a completed service. The dataset aggregate checks were performed on the provided JSON files; application tests, hosting, repository commits and deployment have not been performed. The priority ranking, wrong-number policy, snapshot fallback, role design and endpoint shapes are explicit engineering assumptions to review before implementation.
