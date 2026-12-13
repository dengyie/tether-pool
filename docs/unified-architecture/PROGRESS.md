# Monorepo migration progress

Updated: 2026-12-13 (Asia/Singapore)

## Phase 0 — design and source verification

- Read the unified architecture and review record before editing.
- Main repository: `dengyie/tether-pool`, updated from `origin/main` to `e5688ec`.
- Public share source: `dengyie/mango-connect` `github/main` at `3f9949c`, exactly 49 commits, synchronized with its public remote.
- The local `/Users/mango/project/sub-share` checkout had uncommitted private work and was not used as an import source.
- No Obsidian notes, production hosts, secrets, crontabs, or GitHub settings were changed.

## Phase 1 — monorepo physical merge and contracts

Status: implemented and verified.

Completed:

- Created branch `codex/unify-monorepo` from the updated `origin/main`.
- Moved the original pool tree under `pool/` while keeping the architecture documents at root `docs/unified-architecture/`.
- Imported the public mango-connect history under `share/` with `git subtree`; the public source history remains available through the subtree merge.
- Added the initial `contracts/` schemas/examples, `shared/mango_shared` scaffold, root README, and `CONTRACTS.md`.

Commands and results:

- `python3 -m unittest discover -s share/tests -v` from `share/`: **PASS, 320 tests**.
- `pytest -q` from `pool/`: **PASS, 995 tests**.
- `python3 -m unittest discover -s tests -v` from `share/`: **PASS, 328 tests**.
- `npm run typecheck`, `npm test -- --run`, and `npm run build` from `share/frontend/`: **PASS**; frontend tests: 28 passed.
- Contract/workflow YAML parsing and release-layout checks: **PASS**.

Differences and unresolved items:

- The source architecture document's Phase 1 move and public-history import are separate commits so the subtree command has a clean working tree.
- The root plan file is tracked in the first structural commit; it is process documentation and does not alter runtime behavior.
- The frontend test harness adds a jsdom origin/storage fallback for Node 26; production browser code is unchanged.

## Phase 2 — share usage outbox

Status: implemented and verified.

Completed:

- Added `share/src/usage_outbox.py` with explicit `SHARE_USAGE_OUTBOX=1` gating, deterministic batch IDs when an upstream batch ID exists, atomic durable files, retry-on-failure, and pool duplicate reporting.
- Hooked the outbox after successful local usage accounting; quota state remains authoritative in share and is never rolled back by a pool failure.
- Added a background worker with `outbox_pending` and `bridge_skipped_duplicate` logs.
- Kept `pool/scripts/backbone/ingress_usage_bridge.py` and added a deprecation warning describing the safe handoff sequence.
- Added regression coverage for default-off behavior, deterministic IDs, retries, duplicate delivery, byte direction, and local quota semantics.

Commands and results:

- `PYTHONPATH=src python3 -m unittest discover -s tests -p test_usage_outbox.py -v`: **PASS, 5 tests**.
- `PYTHONPATH=src python3 -m unittest discover -s tests -p test_backbone_wiring.py -v`: **PASS, 5 tests**.
- Pool usage/regression selection: **PASS, 6 tests**.

Safety note: the current pool ledger deduplicates by `batch_id`. New share JSONL
lines carry the same deterministic identity as their outbox record, and the
bridge preserves that identity, so both paths can run during the dual-write
period. Legacy lines without an identity keep the existing bridge behavior.

## Phase 3 — shared imports and manifest versioning

Status: implemented and verified.

Completed:

- Pool compatibility exports now use `mango_shared.region` when the monorepo
  package is present; existing `core.storage_base` imports remain stable.
- Share ingress uses the same shared region vocabulary and records the optional
  `X-Contract-Version` response header.
- Pool emits `X-Contract-Version: ingress-manifest.v1` on the public manifest.
- Share performs one best-effort manifest probe at startup when ingress is
  enabled. Failures are logged and do not prevent the HTTP server from starting.
- The guarded share packaging workflow places `mango_shared` under deployed
  `src/` without changing the archive's top-level layout. Gateway NodeExport
  API work remains outside this repository.

Commands and results:

- `python3 -m pytest -q tests/test_backbone_entries.py tests/test_api_split_modules.py`: **PASS, 20 tests**.
- `PYTHONPATH=src python3 -m unittest discover -s tests -p test_ingress.py -v`: **PASS, 29 tests**.
- `PYTHONPATH=src python3 -m unittest discover -s tests -p test_backbone_wiring.py -v`: **PASS, 6 tests**.
- Repository regression coverage now compares the 56-entry shared alias map
  with the 56-entry `pool/core/storage_base.py` fallback and exercises every
  alias through share ingress. The hourly checker retains its independent
  52-entry production map; tests verify it is a value-compatible subset with
  four underscore aliases intentionally absent (`hong_kong`, `south_korea`,
  `united_kingdom`, and `united_states`).
- Full pool/share/frontend verification is recorded under Phase 1 and Phase 4 below.

Differences and unresolved items:

- Existing share deploy archives do not contain a top-level `shared/` directory;
  the workflow transforms the pure package into `src/mango_shared` for the
  receiver's stable import path. No gateway export API is implemented here.

Follow-up verification after the packaging and startup probe fixes:

- `python3 -m pytest -q` from `pool/`: **PASS, 995 tests**.
- `python3 -m unittest discover -s tests -v` from `share/`: **PASS, 329 tests**.
- `npm run typecheck`, `npm test -- --run`, and `npm run build` from
  `share/frontend/`: **PASS**; frontend tests: 28 passed.
- `PYTHONPATH=shared python3 -m unittest discover -s shared/tests -v`,
  `python3 -m compileall -q pool share shared`, and `git diff --check`:
  **PASS**.
- All root workflow YAML files parse successfully. A staged release archive
  contains exactly the top-level `assets/`, `scripts/`, and `src/` directories,
  includes `src/mango_shared/health_map.py`, and contains no bytecode files
  (85 entries in the local archive check). GitHub Actions uses Ubuntu tar with
  deterministic `--sort=name`; the macOS check used the same layout without
  that GNU-only ordering flag.
- `start_manifest_probe()` now launches the best-effort network probe on a
  daemon thread so an ingress timeout cannot delay HTTP socket binding; the
  regression test covers the non-blocking startup path.

## Phase 4 — health vocabulary

Status: implemented and verified. Scope is limited to
`shared/mango_shared/health_map.py` and documentation; no Grafana dashboard or
runtime state-machine wiring is planned.

Completed:

- Added explicit share-to-pool and pool-to-share diagnostic mappings,
  including `half_open` and `unprobed` handling.
- Unknown states raise by default, with an explicit `default=` escape hatch for
  display paths.
- Added pure unit coverage for every documented state and unknown-state
  behavior. The map is not imported by either service runtime state machine.

Final verification:

- `python3 -m pytest -q` from `pool/`: **PASS, 995 tests**.
- `python3 -m unittest discover -s tests -v` from `share/`: **PASS, 328 tests**.
- `npm run typecheck` from `share/frontend/`: **PASS**.
- `npm test -- --run` from `share/frontend/`: **PASS, 28 tests**.
- `npm run build` from `share/frontend/`: **PASS**; committed static output unchanged.
- `PYTHONPATH=shared python3 -m unittest discover -s shared/tests -v`: **PASS, 10 tests**.
- `python3 -m compileall -q pool share shared`: **PASS**.

## Human release steps after review

No production release has been performed. After review, an operator must configure
the `production` environment secrets in `dengyie/tether-pool`, disable the old
mango-connect deploy workflow, enable the guarded share workflow, manually verify
health, and only then archive mango-connect. Gateway NodeExport API work remains
in the gateway repository.

## CI and alias regression follow-up — 2026-12-13

- Pool CI exposed a host-dependent test failure: GitHub runners have
  `/run/systemd/system`, so `hourly_conn_check.py` selected its systemd branch
  while the two restart tests only mocked `supervisorctl` and returned its
  `RUNNING` status. The tests now pin `_IN_CONTAINER=True` to the mocked
  supervisor branch; production restart selection remains host-detected and
  unchanged.
- `share/tests/test_usage_outbox.py` adds `share/src` to `sys.path`, so the
  test passes both through unittest discovery and as a standalone file.
- Shared region import failures in `share/src/ingress.py` now emit an explicit
  warning before using the legacy fallback. A release-layout test confirms
  archives containing `src/mango_shared` import `mango_shared.region`.
