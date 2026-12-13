# Tether Pool + Mango Connect

This repository is the `dengyie/tether-pool` monorepo. It contains two
independently deployed services that share documented contracts:

- `pool/` is the TetherPool control plane and gateway. It continues to run from
  `/opt/ip-pool` on ports `9100` and `9101`.
- `share/` is the mango-connect public subscription service. It continues to
  run from `/personal/sub-share` on port `2054`.
- `contracts/` contains versioned descriptions of the existing pool, share, and
  gateway interfaces.
- `shared/` contains small, pure Python helpers. It is not a third service.

The share release workflow packages `shared/mango_shared` inside the deployed
`src/` tree, while the archive keeps the historical top-level `assets/`,
`scripts/`, and `src/` directories.

The two processes keep separate credentials, state, release cadence, and
failure domains. Share continues to read the gateway export at
`/personal/clash/airports/mango-clash.yaml`; it does not use pool's
`/v1/export/clash` as its subscription source. `profile-title` remains
`mango-connect`, and the current Backbone pilot user remains `mango`.

The `share/` tree imports the 49 commits published by
`dengyie/mango-connect`. Private history and local state from the separate
`sub-share` checkout are not included. The original pool history remains
reachable on the main line and its files are now under `pool/`.

See [CONTRACTS.md](CONTRACTS.md), [pool/README.md](pool/README.md),
[share/README.md](share/README.md), and the
[unified architecture](docs/unified-architecture/统一架构开发文档.md).

## Usage migration

Phase 2 adds an opt-in share usage outbox. It is disabled by default, keeps
failed pool pushes for retry, and never rolls back share quota writes. New
JSONL lines carry the same deterministic batch IDs as the outbox, so the
existing bridge can remain active during the dual-write period without double
counting.
