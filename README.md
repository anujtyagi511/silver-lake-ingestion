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

## Security and assumptions

Tenant and care-manager scope come from the authenticated principal. Responses are explicitly allowlisted and sensitive responses use `Cache-Control: no-store`. Source payloads, quarantine data, audit data, and credentials are not registered in the public API or ordinary logs. Higher-risk members rank first; wrong-number, opt-out, pending, deceased, missing-phone, and unavailable-channel members are excluded from outreach worklists. Claims remain evidence and never close a care gap without a supplied clinical rule. Source identity is tenant/source/mbr_id; no fuzzy demographic matching is performed.

## Architecture note

At larger scale, retain this relational modular service but move bounded feed pages to durable workers with per-tenant rate limiting, checkpoints, retry/backoff, and a protected dead-letter/review store. Acknowledge work only after transactional persistence. PostgreSQL composite indexes serve tenant/source/member and tenant/manager reads; partition append-only source, event, and audit history only after measuring growth. This favors strong consistency and simple operations over horizontal write scalability. Monitor freshness, quarantine spikes, queue lag, storage, and lookup p95. The current delivery intentionally defers a broker, scheduler, production DLQ operations, load testing, and Kubernetes.

## AI-use note

AI assistance was used to inspect the supplied specification, draft the Django/DRF implementation, add independently invented tests, review privacy and tenant-scope behavior, and run local PostgreSQL/Docker verification. Supplied export contents were kept out of prompts, logs, Git, Docker context, and reports. Aggregate counts may be reported; identifiable rows and credentials are not.

## Current limitations

Cross-tenant foreign-key consistency is enforced by model validation and service boundaries rather than database-native composite foreign keys. Historical correction of currently blocked outreach records requires a separate reviewed workflow. Production deployment, HTTPS verification, queue operations, and load testing remain deployment-owner responsibilities.
