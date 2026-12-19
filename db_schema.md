# PostgreSQL schema

This document describes the application-owned PostgreSQL schema. Django creates the tables with the `core_` prefix; Django authentication tables use the `auth_` prefix.

## Relationship diagram

```mermaid
erDiagram
    AUTH_USER ||--o{ CORE_TENANTMEMBERSHIP : has
    AUTH_USER ||--o{ CORE_CONTACTOUTCOME : records
    CORE_TENANT ||--o{ CORE_SOURCEFEED : owns
    CORE_TENANT ||--o{ CORE_CAREMANAGER : owns
    CORE_TENANT ||--o{ CORE_TENANTMEMBERSHIP : scopes
    CORE_TENANT ||--o{ CORE_INGESTIONRUN : owns
    CORE_TENANT ||--o{ CORE_SOURCERECORD : owns
    CORE_TENANT ||--o{ CORE_GOLDENMEMBER : owns
    CORE_TENANT ||--o{ CORE_CLAIM : owns
    CORE_TENANT ||--o{ CORE_CONTACTOUTCOME : owns
    CORE_TENANT ||--o{ CORE_MERGEAUDIT : owns
    CORE_TENANT ||--o{ CORE_QUARANTINERECORD : owns

    CORE_SOURCEFEED ||--o{ CORE_INGESTIONRUN : receives
    CORE_SOURCEFEED ||--o{ CORE_SOURCERECORD : supplies
    CORE_SOURCEFEED ||--o{ CORE_GOLDENMEMBER : namespaces
    CORE_SOURCEFEED ||--o{ CORE_CLAIM : supplies
    CORE_SOURCEFEED ||--o{ CORE_QUARANTINERECORD : references
    CORE_INGESTIONRUN ||--o{ CORE_SOURCERECORD : contains
    CORE_INGESTIONRUN ||--o{ CORE_QUARANTINERECORD : contains
    CORE_CAREMANAGER ||--o{ CORE_TENANTMEMBERSHIP : assigned
    CORE_CAREMANAGER ||--o{ CORE_GOLDENMEMBER : manages
    CORE_CAREMANAGER ||--o{ CORE_CONTACTOUTCOME : associated
    CORE_GOLDENMEMBER ||--o{ CORE_CLAIM : has
    CORE_GOLDENMEMBER ||--o{ CORE_CONTACTOUTCOME : has
    CORE_GOLDENMEMBER ||--o{ CORE_MERGEAUDIT : audited
    CORE_SOURCERECORD ||--o{ CORE_MERGEAUDIT : explains
```

## Core tables

### `core_tenant`

Tenant boundary for all business data.

- `id` — UUID primary key
- `slug` — globally unique tenant identifier
- `created_at` — timezone-aware creation timestamp

### `core_sourcefeed`

Trusted source namespace inside a tenant.

- `tenant_id` — foreign key to `core_tenant`
- `slug`, `display_name`, `is_active`
- `metadata` — JSON configuration/metadata
- Unique: `(tenant_id, slug)`
- Index: `(tenant_id, is_active)`

### `core_caremanager`

Tenant-scoped care-manager directory.

- `tenant_id`, `name`, `created_at`
- Unique: `(tenant_id, name)`
- Index: `(tenant_id, name)`

### `core_tenantmembership`

Maps a Django user to one tenant and role.

- `user_id` — `auth_user`
- `tenant_id` — `core_tenant`
- `role` — `operator`, `care_manager`, or `agent`
- `care_manager_id` — optional assigned scope
- Unique: `(user_id, tenant_id)`
- Index: `(tenant_id, role)`

Care-manager assignments are validated to belong to the same tenant.

### `core_ingestionrun`

One import attempt and its aggregate counters.

- `tenant_id`, `source_feed_id`
- `status` — running, completed, or failed
- `started_at`, `finished_at`
- `received_count`, `applied_count`, `duplicate_count`, `stale_count`, `quarantined_count`
- Indexes: `(tenant_id, started_at DESC)`, `(tenant_id, status)`

### `core_sourcerecord`

Durable receipt of an accepted source row. The original parsed JSON is retained here and is not returned by public APIs.

- `tenant_id`, `source_feed_id`, optional `ingestion_run_id`
- `record_type` — member or claim
- `fingerprint` — SHA-256 canonical record fingerprint
- `payload` — JSON source record
- `snapshot_date`, `received_at`, `status`
- Unique replay key: `(tenant_id, source_feed_id, record_type, fingerprint)`
- Indexes: `(tenant_id, source_feed_id, record_type)`, `(tenant_id, received_at DESC)`

### `core_goldenmember`

Current merged member projection used by lookup, search, eligibility, and worklist APIs.

- Identity: `tenant_id`, `source_feed_id`, `mbr_id`
- Demographics: `first_name`, `last_name`, `birth_year`, `sex`, `phone`, `preferred_language`
- Care state: `risk_tier`, `open_gaps`, `care_manager_id`, `enrollment_status`
- Contact projection: `last_contact_at`, `last_contact_outcome`, `contact_prefs`
- Provenance: `field_provenance` JSON
- Retirement: nullable `retired_at` and `retirement_reason`; retired members are excluded from active lookup, worklist, and export candidates
- Unique identity: `(tenant_id, source_feed_id, mbr_id)`
- Risk constraint: `risk_tier` is null or between 1 and 4
- Indexes:
  - `(tenant_id, source_feed_id, mbr_id)`
  - `(tenant_id, care_manager_id, enrollment_status)`
  - `(tenant_id, enrollment_status, risk_tier)`
  - `(tenant_id, care_manager_id, risk_tier, last_contact_at)`
  - `(tenant_id, retired_at)`

### `core_claim`

Evidence from a source claim export. Claims do not automatically close care gaps.

- `tenant_id`, `source_feed_id`, optional `member_id`
- `source_mbr_id`, `code`, `note`
- `received_date`, `service_date`, `fingerprint`, `created_at`
- Unique replay key: `(tenant_id, source_feed_id, fingerprint)`
- Indexes: `(tenant_id, source_feed_id, source_mbr_id)`, `(tenant_id, member_id, service_date)`

### `core_contactoutcome`

Append-only historical contact event plus idempotency state.

- `tenant_id`, `member_id`, optional `care_manager_id`, optional `actor_id`
- `occurred_at`, `outcome`, `channel`
- `origin`, `operation`, `event_key`, `idempotency_key`, `payload_fingerprint`
- Unique event: `(tenant_id, event_key)`
- Conditional unique idempotency key: `(tenant_id, actor_id, operation, idempotency_key)` when the key is present
- Constraint: an idempotency-keyed event must have an actor
- Indexes: `(tenant_id, member_id, occurred_at DESC)`, `(tenant_id, created_at DESC)`

### `core_mergeaudit`

Compact explanation of merge decisions.

- `tenant_id`, `member_id`, optional `source_record_id`
- `decision_key`, `changed_fields` JSON, `reason`, `created_at`
- Unique: `(tenant_id, decision_key)`
- Index: `(tenant_id, member_id, created_at DESC)`

### `core_quarantinerecord`

Accountable storage for invalid, ambiguous, or failed source rows.

- `tenant_id`, optional `ingestion_run_id`, optional `source_feed_id`
- `record_type`, `reason_code`, `safe_reference`
- Optional `payload`, `review_status`, `created_at`
- Indexes: `(tenant_id, review_status)`, `(tenant_id, created_at DESC)`

### `core_outreachexportevent`

Durable, ordered tenant event ledger for the Stage 3 Flow export.

- `tenant_id`, tenant-scoped `sequence`, `event_key`
- `kind` — `upsert` or `tombstone`
- `golden_member_id` — immutable golden-member UUID when available
- `mbr_id` — exported immutable golden-member ID string
- `payload` — strictly allowlisted upsert or tombstone JSON
- `created_at`
- Unique: `(tenant_id, sequence)` and `(tenant_id, event_key)`
- Indexes: `(tenant_id, sequence)`, `(tenant_id, created_at)`

The tenant row is locked while assigning a sequence, so event-producing transactions serialize their committed order. Cursors are HMAC-signed with Django's secret key and include the tenant UUID, position, and high-water mark. The export service applies a 90-day retention window when reading events.

## Tenant integrity

Foreign keys prevent deletion of referenced business records with `PROTECT`. Model validation also checks that source feeds, care managers, ingestion runs, source records, members, claims, outcomes, audits, and quarantine records all belong to the same tenant. Tenant identity and care-manager scope are derived from the authenticated membership, never from an untrusted request field.

## Timestamp and JSON rules

All Django timestamps are timezone-aware. Ingestion normalizes contact timestamps to UTC before comparison. JSON fields are used for source payloads, open gaps, contact preferences, field provenance, merge changes, and quarantine payloads. Raw JSON is retained for controlled operational review, not exposed through public API responses or ordinary logs.

## Important limitation

Tenant consistency is enforced by Django validation and service boundaries in addition to ordinary foreign keys. PostgreSQL-native composite foreign keys are not currently used, so all writes must continue through the validated model/service paths.
