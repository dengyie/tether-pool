# Runtime contracts

These schemas record the interfaces that already exist between the independently
running pool and share services. They are descriptive in Phase 1; they do not
change runtime behavior.

- `ingress-manifest.v1.yaml`: pool public entry list consumed by share.
- `traffic-ingest.v1.yaml`: node-agent and relay reports consumed by share.
- `usage-push.v1.yaml`: pool usage ledger endpoint used by the existing bridge
  and, when enabled, the Phase 2 share outbox.
- `node-export.v1.yaml`: the gateway-owned Clash YAML source. Phase 1 and 2 keep
  `/personal/clash/airports/mango-clash.yaml`; the ETag API is a Phase 3 task in
  the separate gateway repository.

`up` means client-to-entry bytes and maps to pool `bytes_out`; `down` means
entry-to-client bytes and maps to pool `bytes_in`. Examples contain only fake
hosts, users, and keys.
