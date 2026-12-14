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
failure domains while operating on one unified SSOT pool:
- `pool/` exposes `GET /v1/export/clash?mode=share` (`clash-export.v1`) with
  per-node scoped `exp_*` HMAC credentials and region balancing, plus admin
  governance via `POST /v1/nodes/{name}/share-policy` and
  `GET /v1/export/clash/share-summary`.
- `share/` preserves Clash's self-hosted / whitelist node pool (`share-nodes.json`
  and `[自建]`), and merges the live `pool_feed` overlay (`SHARE_POOL_FEED=1`)
  directly from `pool/`, stripping legacy `[ip-pool]` entries from static public
  exports so the master `GATEWAY_PASSWORD` never reaches public subscriptions.
- `profile-title` remains `mango-connect`, and the current Backbone pilot user
  remains `mango`.

The `share/` tree imported the 49 commits published by the now-archived
`dengyie/mango-connect` repository; all ongoing `pool/`, `share/`, `shared/`, and
`contracts/` development lives here in `dengyie/tether-pool`.

See [CONTRACTS.md](CONTRACTS.md), [pool/README.md](pool/README.md),
[share/README.md](share/README.md), and the
[unified architecture](docs/unified-architecture/统一架构开发文档.md).

## Usage & Deploy Status

- `SHARE_USAGE_OUTBOX=1` dual-writes Backbone ingress usage idempotently via
  deterministic `batch_id` using `shared/mango_shared/bytes_dir.py`, while
  `pool/scripts/backbone/ingress_usage_bridge.py` remains safe to run alongside it.
- `.github/workflows/share-deploy.yml` runs automatically (gated by `Share CI`)
  for `share/**` and `shared/**` changes on `main`; `pool/scripts/deploy_pool.py`
  packages tracked `pool/` files for host synchronization.
