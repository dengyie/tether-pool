# Service contracts

`tether-pool` is a monorepo with two independent processes:

- `pool/` owns exit nodes, Backbone entries, policy, health, and the usage ledger.
- `share/` owns public subscriptions, users, quotas, and node-agent traffic ingest.
- `contracts/` records the HTTP and gateway-file boundaries.
- `shared/` contains pure Python vocabulary used by both services.

Contract headers use `<name>.vN`. Breaking changes require a new major schema
file and an overlap period. Pool's public manifest must never contain private
keys, mesh addresses, user UUIDs, or cleartext passwords. Gateway-owned
`/personal/clash/airports/mango-clash.yaml` supplies self-hosted/whitelist base
nodes while `pool` `/v1/export/clash?mode=share` serves the shared egress overlay.

`GET /v1/backbone/entries` sends `X-Contract-Version:
ingress-manifest.v1`. Share records the header during its best-effort startup
probe when Backbone ingress is enabled; a missing or unknown value is logged
and does not block ordinary subscriptions.

`GET /v1/export/clash` sends `X-Contract-Version: clash-export.v1` (with `status`
and `latency_ms` telemetry). When `IP_POOL_EXPORT_RELAY_HOST` and
`GATEWAY_EXPORT_SECRET` are configured, exported relay entries carry node-scoped
`exp_*` HMAC credentials (`auth_scope: pinned_export`) rather than the master
`GATEWAY_PASSWORD`; `mode=share` excludes `cn`, `residential`/`private`/`self_hosted`,
and unapproved `native` nodes while enforcing per-region balance. Share's direct
`pool_feed` (`SHARE_POOL_FEED=1`) fails closed unless relay entries present valid
`exp_*` credentials, and feeds non-secret node telemetry into `/nodes`, `/health`,
and landing regions. Admins govern overrides via `POST /v1/nodes/{name}/share-policy`
and inspect state via `GET /v1/export/clash/share-summary`.

Health terminology is diagnostic only. `shared/mango_shared/health_map.py`
maps share's four states to the closest pool vocabulary and maps pool's
`half_open` and `unprobed` states to share's `suspect` and `unmanaged` display
states. Neither service imports this map into its state machine.

`POST /v1/health-events`, `GET /v1/health-events`, and `GET /v1/observability/summary`
send `X-Contract-Version: health-events.v1` (`contracts/openapi/health-events.v1.yaml`),
normalizing diagnostic health events into a bounded ring buffer and exposing a strictly
non-secret unified snapshot across pool, share export, and backbone telemetry.

All OpenAPI files under `contracts/openapi/*.yaml` standardize on `3.1.0` and are
validated by `.github/workflows/contracts.yml` (`validate_contracts.py` + PR
`check_breaking.py`).


The share outbox introduced in Phase 2 is opt-in and reuses
`POST /v1/backbone/usage/ingest`. A failed push is retried and never rolls back
share's authoritative `used_bytes` counter. The old JSONL bridge remains during
the transition.
