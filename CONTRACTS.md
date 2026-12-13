# Service contracts

`tether-pool` is a monorepo with two independent processes:

- `pool/` owns exit nodes, Backbone entries, policy, health, and the usage ledger.
- `share/` owns public subscriptions, users, quotas, and node-agent traffic ingest.
- `contracts/` records the HTTP and gateway-file boundaries.
- `shared/` contains pure Python vocabulary used by both services.

Contract headers use `<name>.vN`. Breaking changes require a new major schema
file and an overlap period. Pool's public manifest must never contain private
keys, mesh addresses, user UUIDs, or cleartext passwords. The subscription
source remains the gateway-owned `/personal/clash/airports/mango-clash.yaml`;
pool `/v1/export/clash` is a separate control-plane export.

`GET /v1/backbone/entries` sends `X-Contract-Version:
ingress-manifest.v1`. Share records the header during its best-effort startup
probe when Backbone ingress is enabled; a missing or unknown value is logged
and does not block ordinary subscriptions.


The share outbox introduced in Phase 2 is opt-in and reuses
`POST /v1/backbone/usage/ingest`. A failed push is retried and never rolls back
share's authoritative `used_bytes` counter. The old JSONL bridge remains during
the transition.
