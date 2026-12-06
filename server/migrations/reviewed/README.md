# Provision the reviewed vector schema

This is an explicit operator operation. Leave all reviewed HTTP and MCP features off while provisioning. Ordinary application startup does not run these migrations.

Use an owner-controlled PostgreSQL 17 vector database with pgvector 0.8.6 and the existing public.memories collection. Provision the restricted reviewed_runtime role separately. Use a role without cluster administration, schema creation or credential issuance privileges for reviewed requests. The migration identity must own the collection and have the rights to install its triggers, create the reviewed schema and read the cluster identifier. Use trusted libpq connection settings. Set APP_DB_NAME and POSTGRES_DB to the separate application and vector database names and MEM0_REVIEWED_CLUSTER_ID to the operator-confirmed identity of the vector cluster.

    python server/migrations/reviewed/apply.py

The command serializes provisioning using a transaction advisory lock. An exact rerun verifies the checksums of the applied scripts. An unknown existing schema or migration history requires operator reconciliation. It does not adopt prior experimental schemas. The checksum ledger records migration history and does not attest against arbitrary subsequent manual DDL changes.

Rollback disables reviewed access before reverting application releases. Retain the added schema, grants and receipts for reconciliation. Never run a downgrade that drops this schema as part of application rollback. A physical restore requires coordinated enrollment rotation before serving reviewed operations.

## Dedicated integration topology

The migration ledger covers vector_001 through vector_008 in order. Provision the separate reviewed_collection_service login before applying the migrations. A populated legacy reviewed inventory blocks the collection switch. Reconcile it separately. Existing ordinary rows stay in public.memories. Keep the reviewed schemas and receipts on rollback.

The default mode is off. In the isolated pooled profile configure MEM0_REVIEWED_PG_SERVICE as a libpq service for the dedicated login and vector database. Provide POSTGRES_DB, MEM0_REVIEWED_CLUSTER_ID, MEM0_REVIEWED_ENROLLMENT, MEM0_ORDINARY_CORE_LOGIN, MEM0_SHARED_SIDECAR_LOGIN and MEM0_INDEX_LOGIN from verified deployment inventory. The service registration and credentials are operator-owned. Ordinary and reviewed scopes must have separate roles. Reader registrations are operator-controlled and limited to the disposable backend/environment namespace supported in this candidate.

Use the cross-repository workflow dispatch with immutable companion commits after they are available to the repository's normal read-only checkout. A checkout failure blocks integrated CI. Apply the Core schema and code first, then the dedicated Sidecar, then opt in at the loopback bridge. Upgrading any repository alone leaves the feature disabled. Disable the bridge and dedicated ingress before application rollback.

Migration 008 labels the reviewed growth trigger rejection. Apply the migration before enabling the typed HTTP response. During mixed-version operation an unlabeled rejection or an older Core still produces the previous generic error. Rolling back the application retains the migration, receipts and usage.
