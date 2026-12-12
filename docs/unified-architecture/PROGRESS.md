# Monorepo migration progress

Updated: 2026-12-13 (Asia/Singapore)

## Phase 0 — design and source verification

- Read the unified architecture and review record before editing.
- Main repository: `dengyie/tether-pool`, updated from `origin/main` to `e5688ec`.
- Public share source: `dengyie/mango-connect` `github/main` at `3f9949c`, exactly 49 commits, synchronized with its public remote.
- The local `/Users/mango/project/sub-share` checkout had uncommitted private work and was not used as an import source.
- No Obsidian notes, production hosts, secrets, crontabs, or GitHub settings were changed.

## Phase 1 — monorepo physical merge and contracts

Status: in progress.

Completed:

- Created branch `codex/unify-monorepo` from the updated `origin/main`.
- Moved the original pool tree under `pool/` while keeping the architecture documents at root `docs/unified-architecture/`.
- Imported the public mango-connect history under `share/` with `git subtree`; the public source history remains available through the subtree merge.
- Added the initial `contracts/` schemas/examples, `shared/mango_shared` scaffold, root README, and `CONTRACTS.md`.

Commands and results:

- `python3 -m unittest discover -s share/tests -v` from `share/`: **PASS, 320 tests**.
- `pytest -q` from `pool/`: **blocked before collection** because the current Python environment lacks `pydantic`; pool dependencies are listed in `pool/requirements.txt` and will be installed for the next verification run.
- Contract YAML parsing and workflow checks: pending until workflow files are added.

Differences and unresolved items:

- The source architecture document's Phase 1 move and public-history import are separate commits so the subtree command has a clean working tree.
- The root plan file is tracked in the first structural commit; it is process documentation and does not alter runtime behavior.

## Phase 2 — share usage outbox

Status: implemented, pending full-suite verification.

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

Status: not started.

## Phase 4 — health vocabulary

Status: not started. Scope is limited to `shared/mango_shared/health_map.py` and documentation; no Grafana dashboard is planned.

## Human release steps after review

No production release has been performed. After review, an operator must configure
the `production` environment secrets in `dengyie/tether-pool`, disable the old
mango-connect deploy workflow, enable the guarded share workflow, manually verify
health, and only then archive mango-connect. Gateway NodeExport API work remains
in the gateway repository.
