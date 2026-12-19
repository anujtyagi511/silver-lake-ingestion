# Gravity Stage 2 service

This repository contains a tenant-scoped Django/DRF service for private member and claim ingestion, safe member access, prioritized worklists, and idempotent contact-outcome persistence. Supplied exports belong in `private_data/`; that directory is excluded from Git and Docker.

## Local setup

1. Copy `.env.example` to a private `.env` and set `DJANGO_SECRET_KEY`, database variables, and allowed hosts.
2. Start PostgreSQL with `docker compose up -d db`.
3. Install dependencies in a virtual environment: `pip install -r requirements.txt`.
4. Apply migrations: `python manage.py migrate`.
5. Run checks/tests: `python manage.py check` and `python manage.py test core`.
6. Run locally with `python manage.py runserver` or use `docker compose up --build`.

Private seeding uses aggregate-only output:

```text
python manage.py ingest_exports --tenant <tenant> --source <source> \
  --member-file private_data/members_page_1.json \
  --member-file private_data/members_page_2.json \
  --member-file private_data/members_page_3.json \
  --claims-file private_data/recent_claims.json
```

The service exposes `/healthz`, `/readyz`, authenticated aggregate `/status/`, and the documented authenticated APIs under `/api/v1/`. No endpoint sends outreach communications.

## Stage 3 outreach export

`GET /api/v1/outreach/export/` is a tenant-wide Flow export stream. It is disabled by default and requires a dedicated `flow_export` tenant membership; operator, care-manager, and agent memberships do not grant this permission. Enable it with `OUTREACH_EXPORT_ENABLED=true` only in the intended environment.

Each upsert contains exactly `mbr_id`, `first_name`, `preferred_language`, `care_manager`, `open_gaps`, and `priority`. `mbr_id` is the immutable `GoldenMember.id` UUID, not the source feed's member identifier. `priority` contains the existing worklist components: risk tier, unique open-gap count, never-contacted flag, last-contact timestamp, and the worklist tie-break sequence (`mbr_id`, source slug, immutable golden ID). Tombstones contain only `mbr_id`, `deleted`, and `reason`.

The PostgreSQL export ledger is tenant-scoped and ordered by a tenant sequence serialized through the tenant row lock. The response returns an opaque HMAC-signed tenant-bound cursor even at end-of-stream. Events are considered retained for 90 days. An expired cursor returns HTTP 410; the consumer must restart from a fresh export checkpoint and reconcile according to its own retention/recovery policy. The API re-checks current contact eligibility before returning every upsert, so a queued stale upsert becomes a tombstone rather than leaking an ineligible member.

Existing golden members can be bootstrapped without replaying source files:

```text
OUTREACH_EXPORT_ENABLED=true python manage.py bootstrap_outreach_export
```

Ingestion merges and local contact-outcome projection updates append export events in the same database transaction. Source replay and idempotent outcome replay do not append duplicate export events. The internal `retire_merged_member` service can retire one already-resolved golden member transactionally and emit a `merged` tombstone; it does not perform identity matching or expose a merge endpoint. Retired members are excluded from lookup, worklists, and active export upserts.

## State diagrams

### Ingestion and authorization

```mermaid
stateDiagram-v2
    [*] --> RequestReceived

    RequestReceived --> Unauthorized: No valid token
    RequestReceived --> TenantScopeCheck: Authenticated

    TenantScopeCheck --> AccessDenied: Wrong tenant or role
    TenantScopeCheck --> ValidatePayload: Authorized

    ValidatePayload --> Quarantined: Invalid or ambiguous record
    ValidatePayload --> FingerprintCheck: Valid record

    FingerprintCheck --> DuplicateIgnored: Same fingerprint exists
    FingerprintCheck --> MergeRecord: New record

    MergeRecord --> GoldenMemberUpdated: Newer valid data
    MergeRecord --> ExistingDataPreserved: Older or null data
    GoldenMemberUpdated --> [*]
    ExistingDataPreserved --> [*]
    DuplicateIgnored --> [*]
    Quarantined --> [*]
    Unauthorized --> [*]
    AccessDenied --> [*]
```

### Member outreach eligibility

```mermaid
stateDiagram-v2
    [*] --> MemberCreated

    MemberCreated --> Pending: Enrollment pending
    MemberCreated --> Deceased: Deceased status
    MemberCreated --> OptedOut: Do not contact
    MemberCreated --> WrongNumber: Wrong number unresolved
    MemberCreated --> NoChannel: No phone/channel
    MemberCreated --> Eligible: Safe for outreach

    Pending --> Blocked
    Deceased --> Blocked
    OptedOut --> Blocked
    WrongNumber --> Blocked
    NoChannel --> Blocked

    Eligible --> Worklist: Has open care gap
    Eligible --> NotInWorklist: No open care gap

    Worklist --> ContactAttempt
    ContactAttempt --> OutcomeRecorded

    OutcomeRecorded --> Contacted: Reached/voicemail/no answer
    OutcomeRecorded --> WrongNumber: Wrong number

    WrongNumber --> Blocked
    Contacted --> Eligible

    Blocked --> [*]
    NotInWorklist --> [*]
```

### Contact outcome persistence

```mermaid
stateDiagram-v2
    [*] --> OutcomeRequest

    OutcomeRequest --> Replay: Same key and same payload
    OutcomeRequest --> Conflict: Same key, different payload
    OutcomeRequest --> ValidateMember: New idempotency key

    ValidateMember --> Rejected: Unauthorized or ineligible
    ValidateMember --> CreateOutcome: Authorized and eligible

    CreateOutcome --> UpdateProjection: Event is newest
    CreateOutcome --> PreserveProjection: Event is older

    UpdateProjection --> AuditSaved
    PreserveProjection --> AuditSaved
    Replay --> [*]
    Conflict --> [*]
    Rejected --> [*]
    AuditSaved --> [*]
```

The overall flow is:

```text
Private export -> Validate -> Deduplicate -> Merge golden member
    -> Check eligibility -> Prioritize worklist
    -> Record contact outcome -> Update projection and audit history
```

## Public endpoint reference

Base URL:

```text
https://silver-lake-ingestion-production.up.railway.app
```

| Path | Method | Purpose |
| --- | --- | --- |
| `/healthz` | GET | Confirms that the application process is running. |
| `/readyz` | GET | Confirms that the application can connect to PostgreSQL. |
| `/api/token/` | POST | Exchanges username/password for an API token. |
| `/api/v1/ping/` | GET | Tests authenticated API access. |
| `/status/` | GET | Returns aggregate counts and the latest ingestion status. |
| `/api/v1/ingest/` | POST | Ingests validated member or claim export data. |
| `/api/v1/members/lookup/` | POST | Looks up one authorized member by member ID and source. |
| `/api/v1/members/search/` | POST | Searches authorized members with pagination. |
| `/api/v1/worklist/` | POST | Returns eligible members prioritized for outreach. |
| `/api/v1/outcomes/` | POST | Persists an idempotent contact outcome. |

All paths except `/healthz` and `/readyz` require authentication. Member, worklist, and outcome responses are restricted by tenant and care-manager permissions.

## Security and assumptions

Tenant and care-manager scope come from the authenticated principal. Responses are explicitly allowlisted and sensitive responses use `Cache-Control: no-store`. Source payloads, quarantine data, audit data, and credentials are not registered in the public API or ordinary logs. Higher-risk members rank first; wrong-number, opt-out, pending, deceased, missing-phone, and unavailable-channel members are excluded from outreach worklists. Claims remain evidence and never close a care gap without a supplied clinical rule. Source identity is tenant/source/mbr_id; no fuzzy demographic matching is performed.

## Architecture note

At larger scale, retain this relational modular service but move bounded feed pages to durable workers with per-tenant rate limiting, checkpoints, retry/backoff, and a protected dead-letter/review store. Acknowledge work only after transactional persistence. PostgreSQL composite indexes serve tenant/source/member and tenant/manager reads; partition append-only source, event, and audit history only after measuring growth. This favors strong consistency and simple operations over horizontal write scalability. Monitor freshness, quarantine spikes, queue lag, storage, and lookup p95. The current delivery intentionally defers a broker, scheduler, production DLQ operations, load testing, and Kubernetes.

## AI-use note

AI assistance was used to inspect the supplied specification, draft the Django/DRF implementation, add independently invented tests, review privacy and tenant-scope behavior, and run local PostgreSQL/Docker verification. Supplied export contents were kept out of prompts, logs, Git, Docker context, and reports. Aggregate counts may be reported; identifiable rows and credentials are not.

## Current limitations

Cross-tenant foreign-key consistency is enforced by model validation and service boundaries rather than database-native composite foreign keys. Historical correction of currently blocked outreach records requires a separate reviewed workflow. Production deployment, HTTPS verification, queue operations, and load testing remain deployment-owner responsibilities.
