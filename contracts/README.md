# Runtime contracts

These schemas record the interfaces that already exist between the independently
running pool and share services. They are descriptive in Phase 1; they do not
change runtime behavior.

The pool manifest response includes `X-Contract-Version:
ingress-manifest.v1`. Share records and logs that header during its one-time
startup probe when Backbone ingress is enabled. A missing or unknown header is
diagnostic; the probe does not block startup and the existing stale-cache
behavior remains in force.

- `ingress-manifest.v1.yaml`: pool public entry list consumed by share.
- `clash-export.v1.yaml`: pool generation-cached Clash export (`GET /v1/export/clash?mode=share`) with `X-Contract-Version: clash-export.v1` and per-node scoped `exp_*` relay credentials.
- `health-events.v1.yaml`: diagnostic health-event stream (`POST`/`GET /v1/health-events`) and unified non-secret telemetry (`GET /v1/observability/summary`) with `X-Contract-Version: health-events.v1`.
- `traffic-ingest.v1.yaml`: node-agent and relay reports consumed by share.
- `usage-push.v1.yaml`: pool usage ledger endpoint used by the existing bridge
  and, when enabled, the Phase 2 share outbox.
- `node-export.v1.yaml`: the gateway-owned Clash YAML source (`GET /sub/clash`) with
  `ETag` / `If-None-Match` (`304`) conditional sync in `share/scripts/sync-from-gateway.sh`
  alongside co-located `/personal/clash/airports/mango-clash.yaml`.

All specs under `contracts/openapi/` target OpenAPI `3.1.0` and are checked by
`validate_contracts.py` and `check_breaking.py` in `.github/workflows/contracts.yml`.

`up` means client-to-entry bytes and maps to pool `bytes_out`; `down` means
entry-to-client bytes and maps to pool `bytes_in`. Examples contain only fake
hosts, users, and keys.

## Phase 2 usage transition

`SHARE_USAGE_OUTBOX=1` enables the share worker and durable files under
`SHARE_USAGE_OUTBOX_DIR` (or `<state>/usage-outbox`). The worker posts the
aggregate `ingress:<entry_id>` record to the existing pool usage endpoint and
keeps failed files for retry. Share quota updates are never rolled back.

During transition, the legacy JSONL bridge remains available for rollback. Each
new share JSONL line carries the same deterministic `batch_id` as the outbox,
so the pool ledger deduplicates bridge and outbox delivery. Older lines without
that field retain the bridge's existing offset-based identity.
