# Monorepo migration progress

Updated: 2026-12-17 (Asia/Singapore)

> **Wave 7 / v2.3 Shipped & Verified Live (`1c7afcb`, Obsidian `a7f6f3a6e`, 2026-12-17) | Wave 6 / v2.2 (`3a60566`)**: Wave 7 delivered multi-region Clash share floors (restoring `IP-Pool · 🇺🇸 美国` with `us-west: 10`), outlier-resistant P50/P90 telemetry (`703.7 ms` live share P50), Geo self-healing & canonical Chinese labels (`58/59` entries, merging `singapore+sg`), upgraded `/nodes` UX (`SegmentedControl` source filter, region chips, P50 KPI, `/ippool` CTA), and `tebi` snapshot-backed subscription hygiene (`-5` dead slots -> `28` enabled) + `ip_pool.telemetry.db` vacuum (`123.93 MB -> 96.52 MB`, `auto_vacuum=2`). Full ledger in [深度迭代开发文档.md](./深度迭代开发文档.md).

## Wave 7 / v2.3 — Multi-Region Floors, P50/P90 Telemetry, Geo Self-Healing & Ops Hygiene (Shipped `1c7afcb`, 2026-12-17)

- **Baseline Live Diagnosis (`tebi` Read-Only Probe)**:
  - Pool: `total_nodes=1594` (`healthy=1137`, `degraded=12`, `half_open=25`, `dead=388`, `disabled=32`); `share_export`: `100/100` (`eligible=959`, `qualified=757`, `generation=185`, `p50=664.1ms`, `p90=868.6ms`, `avg=670.1ms`), with `us-west: 1` (despite `226` healthy `clash_proxy` US-West nodes, APAC `83`-band + `misc:8` filled 99/100 slots, causing `IP-Pool · 🇺🇸 美国` to drop under `min_nodes=2`).
  - Telemetry & Geo: 24h `probe_history` avg `1556.1ms` skewed by long-tail failures (max `12986.8ms`) vs curated `p50=664.1ms`; `76` healthy shareable nodes in `misc`; unmerged `singapore:51` + `sg:52`.
  - Hygiene & DB: `hygiene` dry-run flagged `would_disable_slots=[13, 17, 26, 3, 38]` (`remaining_enabled=28`); `ip_pool.telemetry.db` was `123.93 MB` (`freelist_mb=23.38`, `auto_vacuum=0`).
- **M15–M19 Completed & Verified (`1c7afcb4cb34a3f2e4bd2262848b9105c09890a7`, Vault `a7f6f3a6e`)**:
  - `M15` (Worker 7A · `0dd4c9eb`): `export_selector.SelectionConfig` (`region_floors`, `deprioritize_misc`, Pass 3/4 floor protection) + `clash_export_cache` share wiring; shared `finite_latency_ms(..., non_negative=True)` / `finite_percentile` + `store_events` / `routes_observability` / `health-events.v1.yaml` additive `p50_latency_ms` / `p90_latency_ms`; `subscription_parser` SAR/TW `finditer` precedence, `store_nodes` `misc -> probe_region` self-healing & `storage_base._SENTINEL_COUNTRY_CODES` (`XX`/`ZZ`/`T1` guard).
  - `M16` (Worker 7B · `884dbb97`): `share/src/pool_admin.py` `canonical_region` pre-exclusion normalization, 58 `_PUBLIC_REGION_LABELS`, `_sanitize_latency_ms` uniform sanitization, P50/P90 showcase/trends passthrough & `/nodes` `source` / `pool_p50_latency_ms` / `pool_p90_latency_ms` bootstrap fields within the exact 27-module allowlist.
  - `M17` (Worker 7C · `abd4c555`): Showcase/Dashboard/Landing/Admin P50/P90 prominence, `REGION_LABEL` 59-entry parity, compact `<SegmentBreakdownBars>`, `MetricStrip` `whitespace-nowrap`, `MetricLineChart` 3-col header symmetry, `AbortController` + monotonic `reqId` poll guards, uniform `fmtLatencyMs`, and `/nodes` (`NodesPage.tsx`) `SegmentedControl` #57 source filter, region chips, `MetricStrip` #77 P50 KPI & `/ippool` link (`_chunk-page-ippool-2c22897a.js` lazy-only).
  - `M18` (Workers 7D `e8e7ab91` & 7E `99996354`): `contracts/validate_contracts.py` (13), `check_breaking.py` OK, `shared/tests` (12/12), `pool` targeted pytest (97 passed, 1 skipped), `test_ippool_console` (13/13), `test_pool_feed` (8/8), `AccountHttpTests` (51/51), `ruff` (0), `tsc` (0), `vitest` (55/55), `manifest.json` 19/19, 0 `[#hex]`, `gitleaks` (0 leaks), `AUDIT_PASS screenshots=50` Playwright 4-quadrant visual audit & `tether-reviewer` Round 2 `VERDICT: APPROVE`.
  - `M19` (Workers 7F `8c81e762` & 7G `e3beee94`): Pushed `1c7afcb`, 4/4 CI green (`49936074755`, `49936074735`, `49936074784`, `49936074891`), `deploy_pool` (`227` files, 7 services `RUNNING`), snapshot-backed `hygiene` (`disabled_slots=[13, 17, 26, 3, 38]`, `remaining_enabled=28`), `reclaim_telemetry_db.py --apply` (`123.93 MB -> 96.52 MB`, `freelist=0`, `auto_vacuum=2`, `quick_check=ok`), live `share_export` (`us-west: 10`, `p50=703.7ms`, `p90=888.6ms`), restored `IP-Pool · 🇺🇸 美国` (`10` nodes) in live Clash YAML (`238` total / `100` `[ip-pool]`), live `https://clash.mangoqwq.com` checks + `19/19` asset SHA-256 parity passed; Obsidian Vault `a7f6f3a6e` (`6` files synced, `0` errors on edited docs, `97` governance tests PASS).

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


## Port public mango-connect follow-ups — 2026-12-13

Base: tether-pool `origin/main` at `759f8589551cdbcba861f76636ebc153ec7a646c`
(PR #1 merge). Work is on `codex/port-mango-connect-followups`; the primary
`main` worktree was not changed.

Both the initial fetch and completion-time fetch found mango-connect `main` at
`4867ec1e4a13c7cb7c25dc4058351a32bf5eb2b0`. Its ancestor
`3f9949c` is the monorepo import boundary. All three public commits after that
boundary were cherry-picked in chronological order with `-x -Xsubtree=share`,
without conflicts or manual code edits:

| Public source commit | Ported commit | Original subject |
| --- | --- | --- |
| `a8453ff00495b03cbf84d5f8beb8904dc71c88a0` | `71da0ce` | fix(sub): list every received node in PROXY (full-scope gradient leak) |
| `a0877f7ceb77fcd0fce9bc0d0aae6ea262708810` | `023b84f` | fix(sub): complete PROXY in the public full-scope mirror |
| `4867ec1e4a13c7cb7c25dc4058351a32bf5eb2b0` | `b60b5a9` | fix(clients): follow FlClash upstream move to concord-net and new asset names |

Verification against the fetched source tip used byte-for-byte comparisons and
SHA-256 hashes. Each of the following is identical to its corresponding file in
mango-connect `main` at `4867ec1`:

- `share/src/clients.py` matches `src/clients.py`.
- `share/src/render_public.py` matches `src/render_public.py`.
- `share/tests/test_share.py` matches `tests/test_share.py`.

The diff against the merge base contains only these three files and this
progress section. The existing usage outbox, shared aliases, manifest version
handling, `src/mango_shared` packaging, and root workflows are preserved.
`share-deploy.yml` remains `workflow_dispatch` only. The public source history
was fetched from GitHub; no local sub-share private history or second subtree
import was used.

Commands and results (fresh verification after all three cherry-picks):

- `cd pool && python3 -m pytest -q`: **PASS, 998 tests** (Python 3.13.7).
- `cd share && python3 -m unittest discover -s tests -v`: **PASS, 334 tests**.
- `cd share && python3 tests/test_usage_outbox.py`: **PASS, 5 tests**.
- `cd share/frontend && npm run typecheck`: **PASS**.
- `cd share/frontend && npm test -- --run`: **PASS, 28 tests**.
- `cd share/frontend && npm run build`: **PASS**; tracked static bundles unchanged.
- `PYTHONPATH=shared python3 -m unittest discover -s shared/tests -v`:
  **PASS, 10 tests**.
- `python3 -m compileall -q pool share shared`: **PASS**.
- `git diff --check origin/main...HEAD` and working-tree whitespace checks:
  **PASS**.

Local environment note: the default Python 3.14 interpreter lacked `httpx`, so
its initial pool test command stopped during conftest imports before collecting
tests. Re-running the full pool suite with the already installed Python 3.13.7
environment passed; no dependencies or application behavior were changed.

**Before this PR merges, do not deploy share from tether-pool: doing so would
overwrite the fixes already running in production.** This task performs no
production connection, deployment, workflow enablement, outbox activation, or
log-bridge shutdown.


## Port admin owner feed from mango-connect — 2026-12-13

- Updated `mango-connect/main` at completion: `b48f4d3bce0dbb4dd4a6820545260922b060f36a`.
  It is the only public commit after the previous imported tip `4867ec1`.
- Confirmed PR #2 still targeted `main`, remained open, and was at the expected
  head `9292c0edb1c8068ae624ca97ce73e4e482b7f4b3` before the update.
- Cherry-picked `b48f4d3bce0dbb4dd4a6820545260922b060f36a` onto the existing
  `codex/port-mango-connect-followups` branch as `e31bc86`, using
  `git cherry-pick -x -Xsubtree=share`. It applied without conflict. The
  resulting `share/scripts/ci-deploy.sh` keeps both `mango_shared` (from the
  monorepo package check) and `owner_feed` (from the imported commit) in its
  staged module import list; the Share Deploy workflow still packages
  `shared/mango_shared` into `src/mango_shared`.
- All nine files changed by the source commit were compared to the fetched
  source tip. `owner_feed.py`, owner-feed tests, `render_public.py`,
  `render_rules.py`, `share_state.py`, `clients.py`, and `test_share.py` are
  byte-for-byte identical to mango-connect `main`. `.gitignore`, `README.md`,
  and `scripts/bootstrap.sh` are also identical.
- Compared all 174 source files that exist in both mango-connect and `share/`:
  166 are identical. The eight differences are pre-existing monorepo changes:
  `share/scripts/ci-deploy.sh` (keeps `mango_shared` alongside `owner_feed`),
  `share/src/ingress.py` (shared region import and manifest contract-version
  handling), `share/src/server.py` (usage outbox and non-blocking manifest
  probe), `share/src/traffic_ingest.py` (opt-in usage outbox identity and
  enqueue hook), `share/tests/test_backbone_wiring.py` and
  `share/tests/test_ingress.py` (monorepo regressions), and
  `share/frontend/src/__tests__/setup.ts` plus `share/frontend/vitest.config.ts`
  (Node 26/jsdom storage compatibility). None of these was changed by this
  port except the deployment import list. Mango-connect's two
  `.github/workflows/` files are intentionally not copied into the monorepo.
- Confirmed root `.github/workflows/pool-ci.yml`, `share-ci.yml`, and
  `share-deploy.yml` remain unchanged; `share-deploy.yml` is still
  `workflow_dispatch` only. The gateway YAML source, profile title, pilot scope,
  and runtime/deployment boundaries are unchanged.

Verification after the port:

- `cd pool && python3 -m pytest -q` — **PASS, 998 tests** (Python 3.13.7).
- `cd share && python3 -m unittest discover -s tests -v` — **PASS, 346 tests**
  including all 12 owner-feed tests. An initial parallel run exposed a test
  harness race while the frontend build concurrently regenerated static CSS;
  the affected test and the final serial suite passed after the build ended.
- `cd share && python3 tests/test_usage_outbox.py` — **PASS, 5 tests**.
- `cd share/frontend && npm run typecheck` — **PASS**.
- `cd share/frontend && npm test -- --run` — **PASS, 28 tests**.
- `cd share/frontend && npm run build` — **PASS**; static bundles remain
  unchanged after the build.
- `PYTHONPATH=shared python3 -m unittest discover -s shared/tests -v` —
  **PASS, 10 tests**.
- `python3 -m compileall -q pool share shared` — **PASS**.
- `bash -n share/scripts/bootstrap.sh`, `bash -n share/scripts/ci-deploy.sh`,
  and `git diff --check` — **PASS**.

**Do not deploy share from tether-pool before this PR merges and mango-connect
has no newer public commits; such a deployment would overwrite the production
owner-feed feature.** No production connection, deployment, secret or workflow
change was made.

## Port owner-feed cache hardening from mango-connect — 2026-12-14

- Fetched `origin` and `mango-connect` before updating the existing PR. PR #2
  remained open on `codex/port-mango-connect-followups` at `e6c78a4` before
  this update. `mango-connect/main` is now
  `556adee6b3f85252a7b4f8d96ddc8a450f4b5f9b`; no public commits follow it.
- Cherry-picked `556adee6b3f85252a7b4f8d96ddc8a450f4b5f9b` with
  `git cherry-pick -x -Xsubtree=share`. It applied without conflicts as
  `e3169b1`. The five upstream files were preserved under `share/` with the
  original subject and source trailer.
- Compared every one of the 174 files present in both `share/` and
  `mango-connect/main`: 166 are byte-for-byte identical. The eight remaining
  differences are the previously recorded monorepo changes in
  `frontend/src/__tests__/setup.ts`, `frontend/vitest.config.ts`,
  `scripts/ci-deploy.sh`, `src/ingress.py`, `src/server.py`,
  `src/traffic_ingest.py`, `tests/test_backbone_wiring.py`, and
  `tests/test_ingress.py`. All eight required parity files match upstream:
  `share/scripts/bootstrap.sh`, `share/src/owner_feed.py`,
  `share/src/render_public.py`, `share/src/share_state.py`,
  `share/tests/test_owner_feed.py`, `share/src/render_rules.py`,
  `share/src/clients.py`, and `share/tests/test_share.py`.
- The deployment import list still contains both `mango_shared` and
  `owner_feed`; root `pool-ci.yml`, `share-ci.yml`, and `share-deploy.yml` are
  unchanged, and Share Deploy remains `workflow_dispatch` only. The two
  source-repository workflows remain intentionally absent from the monorepo.

Verification after the port (frontend build and share tests did not overlap):

- `cd pool && /Users/mango/project/ip-pool/.venv/bin/python -m pytest -q` —
  **PASS, 998 tests** using the existing repository Python 3.11.15 environment;
  the default Python 3.14 shell lacked `httpx` before collection.
- `cd share && python3 -m unittest discover -s tests -v` — **PASS, 354 tests**,
  including all **20 owner-feed tests**, with a final run after the build.
- `cd share && python3 tests/test_usage_outbox.py` — **PASS, 5 tests**.
- `cd share/frontend && npm run typecheck` — **PASS**.
- `cd share/frontend && npm test -- --run` — **PASS, 28 tests**.
- `cd share/frontend && npm run build` — **PASS**; build completed before the
  final share suite was rerun.
- `PYTHONPATH=shared python3 -m unittest discover -s shared/tests -v` —
  **PASS, 10 tests**.
- `python3 -m compileall -q pool share shared` — **PASS**.
- `bash -n share/scripts/bootstrap.sh` and
  `bash -n share/scripts/ci-deploy.sh` — **PASS**.
- `git diff --check` — **PASS**.

Completion-time fetch again found `mango-connect/main` at
`556adee6b3f85252a7b4f8d96ddc8a450f4b5f9b`, with no newer public commits.

No source tests were removed or skipped. No production connection, deployment,
secret or workflow setting change was made. Do not deploy share from
`tether-pool` before this PR merges and `mango-connect/main` has no newer
public commits; deployment before then would overwrite the owner-feed fixes
already running in production.

## Prepare share release cutover without deploying — 2026-12-14

- Fetched both remotes before starting. `origin/main` contains the PR #2 merge
  commit `62fdb4c6f2458a6f8033cf60f141058aaca4b7eb`; the new branch
  `codex/prepare-share-cutover` starts at that commit. The fetched
  `mango-connect/main` remains
  `556adee6b3f85252a7b4f8d96ddc8a450f4b5f9b`, with no public commits after it,
  so no additional cherry-picks were needed.
- Compared every upstream tracked file that is also present under `share/`:
  **174 common files, 166 byte-for-byte identical, and the same eight recorded
  monorepo differences**: `frontend/src/__tests__/setup.ts`,
  `frontend/vitest.config.ts`, `scripts/ci-deploy.sh`, `src/ingress.py`,
  `src/server.py`, `src/traffic_ingest.py`, `tests/test_backbone_wiring.py`,
  and `tests/test_ingress.py`. The eight release parity files
  (`scripts/bootstrap.sh`, `src/owner_feed.py`, `src/render_public.py`,
  `src/share_state.py`, `tests/test_owner_feed.py`, `src/render_rules.py`,
  `src/clients.py`, and `tests/test_share.py`) still match upstream. The
  deployment import check retains both `mango_shared` and `owner_feed`.
- Reproduced the root `share-deploy.yml` packaging inputs in a temporary local
  archive. The archive had **86 entries and 351029 bytes**, top-level
  directories exactly `assets/`, `scripts/`, and `src/`; it contains
  `src/mango_shared` and `src/owner_feed.py`, and contains no `__pycache__` or
  `.pyc`. macOS BSD tar does not implement the workflow's GNU `--sort=name`
  flag, so the local check used Python `tarfile` with the same source tree,
  exclusions, sorted paths, and root ownership; Ubuntu CI continues to use the
  workflow's original GNU tar command. The staged tree imported all 25 modules
  listed by `share/scripts/ci-deploy.sh` (corrected from the earlier record of 26).
- Checked default behavior without changing runtime code: `SHARE_USAGE_OUTBOX`
  is disabled unless explicitly set to `1`; the renderer source is gateway
  `airports/mango-clash.yaml` and contains no pool `/v1/export/clash` source;
  `PROFILE_TITLE` is `mango-connect`; the Backbone pilot list accepts `mango`;
  and the documented production paths remain `/opt/ip-pool` and
  `/personal/sub-share`. Root `pool-ci.yml`, `share-ci.yml`, and
  `share-deploy.yml` are unchanged; Share Deploy remains
  `workflow_dispatch` only.
- Added [SHARE_CUTOVER.md](SHARE_CUTOVER.md) with operator-only steps. It does
  not contain secret values and does not perform or authorize a deployment,
  workflow change, secret change, production connection, or repository archive.

## Finish monorepo documentation closeout — 2026-12-14

- Fetched `origin/main` at
  `4b04b2e79ef9ae7f0ce24b798b794e773307b36d` and fetched
  `mango-connect/main` at
  `556adee6b3f85252a7b4f8d96ddc8a450f4b5f9b`. The upstream tip has no public
  commits after the imported production version, so no additional cherry-picks
  were needed.
- Corrected the earlier release-package record: the staged import check in
  `share/scripts/ci-deploy.sh` lists **25 modules**, not 26. This is a correction
  to the previous progress entry; the deployment script itself was not changed.
- Clarified `SHARE_CUTOVER.md`: one `workflow_dispatch` starts verification and
  deployment, with deploy waiting on `needs: verify`; rollback now explicitly
  re-enables mango-connect Deploy and manually dispatches Deploy on its `main`
  (unarchive first if necessary). The document also records that the production
  receiver `/personal/sub-share/ci/ci-deploy.sh` is outside the release package
  and that the monorepo `share/scripts/ci-deploy.sh` must not be installed by
  hand without separate review.
- Updated `share/README.md` Quick start to clone `dengyie/tether-pool` and run
  from `share/`, while retaining the historical `dengyie/mango-connect` note.
  Added `OBSIDIAN_统一仓库章节草稿.md` for user review; the Obsidian vault was
  not modified.

The following work remains with the operator or another repository and is not
performed by Codex in this repository:

- Configure the `production` secrets for tether-pool.
- Disable mango-connect Deploy first, then manually dispatch share deployment
  from tether-pool, check service status and public `/login`, and archive
  mango-connect only after the new service is healthy.
- Keep `SHARE_USAGE_OUTBOX` disabled by default. Before disabling the existing
  log bridge, production must show 48 consecutive hours of successful
  reconciliation; that operational check is outside this task.
- Implement the Gateway NodeExport API in the gateway repository; it is not
  implemented here.
- Pool automatic deployment remains out of scope for this D8 round.
- Grafana dashboards remain outside Phase 4 and are not added here.
- Have the user review the Obsidian chapter draft before updating the Obsidian
  source note.

Verification for this documentation-only closeout:

- `cd pool && python3 -m pytest -q` — **PASS, 998 tests**.
- `cd share && python3 -m unittest discover -s tests -v` — **PASS, 354 tests**.
- `cd share && python3 tests/test_usage_outbox.py` — **PASS, 5 tests**.
- `cd share/frontend && npm run typecheck` — **PASS**.
- `cd share/frontend && npm test -- --run` — **PASS, 28 tests**.
- `cd share/frontend && npm run build` — **PASS**; run separately from the
  share unittest suite.
- `PYTHONPATH=shared python3 -m unittest discover -s shared/tests -v` —
  **PASS, 10 tests**.
- `python3 -m compileall -q pool share shared` — **PASS**.
- `git diff --check` — **PASS**.

No runtime code, tests, workflows, secrets, production state, deployment, or
Obsidian note was changed by this closeout.

## Wave 1–3 Unification, SSOT Cutover & CI/CD Graduation — 2026-12-14

Status: implemented, deployed, and verified on production (`tebi`).

- **Wave 1A (`pool/` scoped `exp_*` HMAC credentials & share boundary, commit `366b377`)**:
  Added `exp_<hex>` per-node export tokens (`pool/core/auth_utils.py`),
  `is_node_export_shareable()` excluding `cn`, `residential`/`private`/`self_hosted`,
  and unapproved `native` nodes (`pool/core/export_selector.py`), `mode=share` with
  region balance (`pool/api/clash_export_cache.py`, `pool/api/routes_export.py`),
  and fail-closed `503`/`407` gateway enforcement (`pool/gateway/server.py`).
- **Wave 2 (`share/` direct `pool_feed` SSOT overlay)**:
  Added `share/src/pool_feed.py` (`SHARE_POOL_FEED=1` on production) pulling
  `/v1/export/clash?mode=share` with fail-closed `exp_*` validation, stripping
  legacy `[ip-pool]` entries from `public/mango-share.yaml` and merging onto
  Clash's `[自建]` / whitelist base pool via `apply_subscriber_relay()`.
- **Wave 3 (Governance APIs, `/nodes`/`/health` unification, Phase 2 Outbox, CI/CD)**:
  - `pool/`: added `POST /v1/nodes/{name}/share-policy`, `GET /v1/export/clash/share-summary`,
    `clash_export_cache.invalidate()`, `status`/`latency_ms` export telemetry,
    `shared/mango_shared/bytes_dir.py` integration in `ingress_usage_bridge.py`, and
    `pool/scripts/deploy_pool.py`.
  - `share/`: integrated `pool_feed` non-secret telemetry + `shared/mango_shared/health_map.py`
    into `/nodes`, `landing_regions()`, `effective_node_count()`, `/health` (`pool_feed` +
    `usage_outbox`), non-blocking `probe_pool_feed_at_startup()`, and `SHARE_BACKBONE_API_BASE`
    fallback + `usage_payload()` in `usage_outbox.py`.
  - CI/CD: `pool-ci.yml` and `share-ci.yml` validate `shared/tests`, `contracts/`, shell syntax,
    and LF compliance; `share-deploy.yml` graduated to path-scoped auto-deploy on `main`
    (gated by `Share CI`); `dengyie/mango-connect` archived; `SHARE_USAGE_OUTBOX=1` enabled on
    `tebi` in idempotent dual-write mode.

## Phase 4 Observability, Contracts CI, NodeExport ETag & Cutover Closeout — 2026-12-15

Status: implemented and verified (closing remaining actionable architecture TODOs).

- **Phase 4 HealthEvent & Unified Observability (`pool/api/routes_observability.py`, `pool/core/metrics.py`)**:
  - Added fail-closed `POST /v1/health-events`, `GET /v1/health-events`, and `GET /v1/observability/summary` (`X-Contract-Version: health-events.v1`), normalizing cross-service statuses via `mango_shared.health_map` and exposing non-secret pool/region/export/binding/quarantine/backbone/health-event telemetry for downstream consoles (e.g. `clash.mangoqwq.com` admin views).
  - Extended Prometheus `/metrics` with `ip_pool_share_export_overrides` and `ip_pool_health_events_total`, and added `ops/grafana/tether-pool-unified-dashboard.json`.
  - Updated `pool/scripts/deploy_pool.py` to bundle `shared/mango_shared/*.py` into `/opt/ip-pool/mango_shared/`.
- **Phase 2 Outbox Cutover Gate (`pool/scripts/backbone/check_outbox_cutover.py`)**:
  - Added automated verification CLI checking Share `/health` (`usage_outbox.enabled`, `pending`, `quarantined`, `>=48h` uptime) and Pool `/v1/backbone/reconcile?scope=backbone` (`alert=false`) across recent UTC dates before disabling `ingress_usage_bridge.py` cron.
- **Phase 3 NodeExport ETag Conditional Sync (`share/scripts/sync-from-gateway.sh`)**:
  - Upgraded `sync-from-gateway.sh` to send `If-None-Match`, treat HTTP `304` as a clean no-op, persist `ETag`, and support optional decoupled `SHARE_GATEWAY_SYNC_DEST` atomic writes; covered by `share/tests/test_sync_from_gateway.py`.
- **Contracts Standardization & CI (`.github/workflows/contracts.yml`)**:
  - Standardized all OpenAPI schemas under `contracts/openapi/*.yaml` to `3.1.0`, added `health-events.v1.yaml` and examples (`clash-export.v1.json`, `health-events.v1.json`), added `contracts/validate_contracts.py` and `contracts/check_breaking.py`, and wired `.github/workflows/contracts.yml` + `shared/tests/test_contracts.py`.
- **Security Hygiene (`c91c075`)**:
  - Added `.gitleaks.toml`, `.pre-commit-config.yaml`, `.env.example`, and `.env.*` `.gitignore` hardening across `dengyie/tether-pool`.

## Wave 4 / v2.0 Deep Iteration (Zero-Stale-Cache UI, Targeted Slot Refresh, Source Hygiene & Governance) — 2026-12-16

Status: M0–M5 implemented, verified locally & Playwright-audited (`0` P0, all 6 P1 & visual polish closed, Senior Review **APPROVE**); releasing Wave 3 / M6. Full tracking in [深度迭代开发文档.md](./深度迭代开发文档.md).

- **M1 Frontend Caching & Admin Discoverability (`share/`)**:
  - Enabled Vite `build.manifest: 'manifest.json'` and `hashCharacters: 'hex'` `chunk-<name>-[hash:8].js` filenames (`share/frontend/vite.config.ts`), resolved dynamically via mtime+size-cached manifest preloads in `share/src/ui/shell.py`, served with `Cache-Control: public, max-age=31536000, immutable` on hashed chunks while keeping `/static/ui/manifest.json` `404` (`share/src/web/base.py`), and strictly isolating `page-ippool` / `clash-globe` from non-authorized routes.
  - Extended admin mobile `BottomTabBar` (`AppShell.tsx`) to 5 tabs including `IP池` (without modifying member/anon routes), added `"IP-Pool 运维台"` shortcut button on `AdminPage.tsx`, and wired `#section` hash routing in `IpPoolPage.tsx`.
- **M2 Targeted Refresh & Source Hygiene (`pool/`, `contracts/`, `share/`)**:
  - Added `--slots` targeted single/multi-slot refresh to `pool/scripts/sub_pool_refresh.py` preserving non-targeted proxies, listeners, `nodes.yaml`, `sub_slots.json`, and bindings with target-port rollback gates and `.sub_registry.lock` coordination (`FAILS_STATE` + `zero_healthy_streak` / `last_healthy_at` tracking).
  - Added `POST /v1/subscriptions/hygiene` (`pool/core/subscription_registry.py`, `pool/api/routes_subscriptions.py`) with atomic `_locked()` `min_age_hours` / `min_remaining_enabled` guardrails and reversible `# DISABLED_HYGIENE` soft-disable, plus `HygieneDrawer` & per-source `"仅刷新"` in `/ippool`.
- **M3 Governance Deepening & Cross-Service Health Events (`pool/`, `contracts/`, `share/`)**:
  - Added `POST /v1/nodes/share-policy/batch` (last-wins dedupe + single export cache invalidation), non-secret `selected_nodes` Top-30 preview in `/v1/observability/summary`, `Prober` `on_health_transition` + opt-in `NodePool` `SHARE_HEALTH_EVENTS_PUSH=1` event push (`source="share"`), fail-closed `ADMIN_OPERATOR_PATHS` auth (`pool/api/auth.py`), and `NodeInspectorDrawer` (race-guarded probe/reset circuit), Section 4 multi-select/residential preset, and Section 5 Quarantines + Outbox Cutover Board.
- **M4 Telemetry Reclamation & Reconcile Noise Floor (`pool/`)**:
  - Enabled `PRAGMA auto_vacuum = INCREMENTAL` for fresh telemetry DBs, best-effort `incremental_vacuum(2000)` in `prune_event_tables()`, and added `pool/scripts/reclaim_telemetry_db.py` (`--dry-run` / `--apply` / `--backup-to`).
  - Added backwards-compatible `min_drift_bytes` (`default=0` in API, `default=65536` in `check_outbox_cutover.py` and `IP_POOL_RECONCILE_MIN_DRIFT_BYTES` in `routes_observability.py`) aligned with UI Cutover Board.
- **M5 Local & Visual Verification**:
  - `contracts/validate_contracts.py` (13 artifacts PASS), `contracts/check_breaking.py` (OK), `shared/tests` (12/12 PASS), `share/frontend` (`tsc` + `vitest` 35/35 PASS + clean hashed build), `ruff` (PASS), `gitleaks` (0 leaks), Playwright Chromium 4-quadrant visual/runtime re-audit (`40` route views + `8` drawer checks `200`/0 errors/0 overflow), Senior Code Review **APPROVE**.
- **M6 Production Release & Live Verification (`4807c6b049cfbca15dadf72f5917daa400bf808d`)**:
  - GitHub Actions on `4807c6b`: `Contracts CI` (`49775396714`), `Pool CI` (`49775396583`), `Share CI` (`49775396588`), `Share Deploy` (`49775396741`) all `success`.
  - Deployed `pool/` via `pool/scripts/deploy_pool.py --host tebi --restart` (`/opt/ip-pool/.DEPLOYED_SHA` & `/personal/sub-share/.release` both `4807c6b...`, strictly 4 `ip-pool-*` units + `mango-share` + `relay-meter` + `easytier` `RUNNING`, both SQLite DBs `quick_check = ok`, `0600` perms intact).
  - Live checks: `/v1/observability/summary` returns 30 zero-secret `selected_nodes` and `reconcile.min_drift_bytes=65536` (`alert=false` for both `2026-12-16` and `2026-12-15`); `/v1/subscriptions/hygiene` (`dry_run=true`) inspected 29 enabled slots safely (`would_disable_slots=[13,17,26,3]`, `/etc/ip-pool-secrets.env` unchanged); `/v1/feedback/bans` enforces `401` unauthenticated / `200` admin; `reclaim_telemetry_db.py --dry-run` reports `37.29 MB` reclaimable freelist (`123.93 MB` total); public edge `https://clash.mangoqwq.com/login` preloads hashed `chunk-page-login-844addad.js` (`Cache-Control: public, max-age=31536000, immutable`) and `/static/ui/manifest.json` returns `404`.
  - Obsidian vault synced (`IP-Pool 全局双栈出口池与代理路由运维手册.md`, `mango-share 订阅分享站运维手册.md`, `Mango Backbone 自建代理骨干架构设计.md`, `00.MOC/生产变更速记.md`, `00.MOC/AI-DOC-ROUTER.md`, `00.MOC/routers/vps-network.md`, `00.MOC/技术笔记索引.md`); `check-router-budget` (`0`), `scan-doc-governance` (`error=0`, `OK_WITH_WARNINGS`), `scan-stale-docs --strict-status --strict-tldr` (`OK`, `scanned_md=3894`, 0 stale / 0 secrets), `doc_governance` unittest (`97 tests OK`).

## Wave 5 / v2.1 + Track C + Track A + SUB45 — 2026-12-16

Status: implemented, audited, deployed (`c428a9a20cd875b2d1c006dc5b6d3f4a97be832a`), and verified live on `tebi`. Full ledger in [深度迭代开发文档.md](./深度迭代开发文档.md).

- **M7 Pool Observability, Trends & Overnight Hygiene (`pool/`, `contracts/`)**:
  - Added server-side filtered/sorted/paginated `GET /v1/observability/nodes`, cached `GET /v1/observability/trends` (`idx_circuit_events_created_to`, local naive ISO windowing, `math.isfinite` guard), enriched `summary` (`bindings.by_service`, `tombstones`, non-secret `backbone.entries`, `backbone.top_latency`), structured `sub_refresh_runs.jsonl` (fixing `.sub_registry.lock` path resolution when env-redirected), `pool/scripts/sub_hygiene_cli.py` + `run_overnight_refresh.sh` integration, and fail-closed `Depends(require_agent)` auth on `GET /v1/export/clash/share-summary`.
- **M8 Share BFF Lifecycle, Modular Console & Visual Hardening (`share/`)**:
  - Upgraded `pool_admin.fetch_nodes()` (`/v1/observability/nodes` with 404 rolling-upgrade fallback, finite float/int guards), added `/ippool/api/trends` and audited admin/CSRF `/ippool/api/nodes/{probe-target,toggle,rehome,revive}` BFF routes, modularized `IpPoolPage.tsx` (2,293 -> 451 lines) into 9 `components/ippool/*` modules bundled strictly in isolated `chunk-page-ippool-<8hex>.js`, added `MetricLineChart` trends, service bindings, `recent_runs`, Backbone/Tombstones views, solid opaque mobile sticky header (`bg-[var(--paper-solid)]`), and uniform `nodesTotal` pagination.
- **Track C Clash × IP-Pool Quality Expansion & Regional Groups (`pool/`, `contracts/`, `share/`)**:
  - Switched `mode="share"` diversity to upstream `source_bucket_of()` (`use_source_diversity=True`, preventing `huawei-sub-bridge` fault-domain throttling across independent sources), excluded shared `warp_ipv6` unless `share_allow`, scaled `region_cap` (`max(6, ceil(limit * 0.20))`) & `source_cap` (`max(8, ceil(limit * 0.22))`), raised export/feed limits to `200`, defaulted `SHARE_POOL_LIMIT=100`, added `fetch_feed(..., force=True)` TTL bypass on manual sync/policy update, enforced fail-closed legacy `[ip-pool]` stripping during feed outages, and generated `IP-Pool` (`lazy: true`) + 7 regional `IP-Pool · <Region>` `url-test` groups placed right after `AUTO` in `PROXY`.
- **M9 Verification & Senior Code Review**:
  - `contracts/validate_contracts.py` (`13` artifacts PASS), `check_breaking.py` (OK), `shared/tests` (`12/12` PASS), `share/frontend` (`tsc`, `vitest 40/40`, 18-file 1:1 `manifest.json` parity), `ruff` (PASS), `bash -n` (PASS), `share` unittest (`25/25` PASS), `pool` targeted suites (`57/57` test bodies PASS locally + POSIX `fcntl` mock check), Playwright Chromium 4-quadrant audit (`visual_audit_v4`, `40/40` routes `200`, `0` errors, `manifest.json -> 404`, `immutable` chunks, solid mobile header `0%` bleed-through), `gitleaks` (`0 leaks`), and Senior Code Review **APPROVE** (`0 P0 / 0 P1 / 0 P2`).
- **M10 Release, Track A, Live Tuning & SUB45 Verification (`c428a9a`)**:
  - 4/4 GitHub Actions green on `c428a9a`: `Contracts CI` (`49802777019`), `Pool CI` (`49802777106`), `Share CI` (`49802777127`), `Share Deploy` (`49802777445`).
  - Deployed `pool/` via `deploy_pool.py --host tebi --restart`, enabled `SHARE_HEALTH_EVENTS_PUSH="1"` & `SHARE_POOL_LIMIT="100"` in `/etc/supervisor/conf.d/mango-share.conf` (backup `.bak.20261216-wave5` `0600`), and updated `/etc/ip-pool-secrets.env` `IP_POOL_EXPORT_REGION_CAP=6 -> 0` (backup `.bak.20261216-regioncap0` `0600`).
  - Live `mode=share&limit=100` export jumped `30/37 -> 100` (`clash_proxy=100`, `warp_ipv6=0`, `ipv4_capable=92`, `100/100 exp_*`, `SG 20 / HK 16 / US-W 16 / JP 12 / EU 9 / KR 3 / TW 2`, `p50=699.3ms`, `p90=1019.2ms`, `avg=715.3ms`); subscriber Clash YAML verified (`239` proxies, `100` `[ip-pool]`, `7` regional `lazy` groups, `0` dangling refs); `/static/ui/manifest.json` `404`; `PRAGMA quick_check = ok`.
  - **Track A (`JP-Tokyo`, `:11486`)**: onboarded `standalone-202612-jp-tokyo-01` via `mesh-gcp-tw-relay` (`exit_ip=45.124.207.229`, `1023.8ms`, `private`, strictly 4 `ip-pool-*` units `RUNNING`, `0` leakage into `mode=share`).
  - **SUB45–48 Live Subscription Onboarding (`2026-12-16..17`)**: `SUB45` (`12kg-anytls-hy2`, `55/123` alive -> `1635`), `SUB46` + `SUB47` (`chuixue-vless` + `ronancat-freesub`, joint `--slots 46,47`, `14` alive -> `1649`), and `SUB48` (`yoyapai-20261216`, `290` preflight / `197` merged / `10` alive via `job-1797445196333`, `95.33s`, `2/2` IT `test_node` healthy -> `total_nodes=1659`, `healthy=1059`, `share_export_eligible=867`, `share_export=100`).
  - Obsidian vault synced (`403e53a95`, `8` files); `check-router-budget` (`0`), `scan-doc-governance` (`error=0`, `OK_WITH_WARNINGS`), `scan-stale-docs --strict-status --strict-tldr` (`OK`, `scanned_md=3897`, `0` stale / `0` secrets), `doc_governance` unittest (`97 tests OK`).

## Wave 6 / v2.2 Public IP-Pool Data Dashboard & Unified Console — 2026-12-17

Status: implemented, audited across 4 quadrants, reviewed (**APPROVE**), deployed (`3a60566aeee03e65841e25ae21776f6277d9426c`), verified live (`tebi` + `https://clash.mangoqwq.com`), and synced to Obsidian Vault (`b9f610cf6c4ff76ec025f8200de6f8c998a60cb8`). Full specification in [深度迭代开发文档.md](./深度迭代开发文档.md).

- **M12 Backend Public Showcase BFF & RBAC (`share/src/`)**: Added TTL-cached (`30s`/`5s` neg TTL showcase at `2.5s` timeout, `60s` bounded `24/72/168` trends preserving `None` for nullable fields), strict allowlist sanitization (`fetch_public_pool_showcase` / `fetch_public_trends`) stripping `subscriptions`, `bindings.by_service`, `quarantines`, `tombstones`, `backbone`, `share_allow_nodes`/`selected_nodes`, `exit_ip`, `circuit_opens`, and `cn`/`cn-`/`zh-cn` regions; opened read-only `/ippool` (`ippool-public`) & `/ippool/api/public/{overview,trends}` for `anon`/`user` while keeping all admin APIs/writes `401`/`403` + CSRF + audit; fixed exact chunk regex preload isolation in `ui/shell.py`; kept exact `27` top-level `share/src/*.py` modules.
- **M13 Frontend & `/awesome-ui-kit` Upgrade (`share/frontend/`)**: Ported `#88 TargetGauge`, added isolated `components/showcase/` (`PoolShowcaseBoard`, `DashboardPoolShowcasePanel`, `pool-showcase` chunk), `IpPoolPublicPage`, extracted lazy `IpPoolOpsWorkspace`, upgraded `/admin` into 3-tab unified management center (`Tabs` #55), upgraded `/` & `/dashboard`, fixed mobile `Tabs` wrapping, offscreen `AnimatedCounter`, `#how-it-works` `.mc-section-lazy`, solid `bg-[var(--paper-solid)]` `AppShell` mobile sticky header, and `PoolShowcaseBoard` `trendRangeRef` P1 hook race.
- **M14 Verification, Release & Sync**: `tsc` (`0`), `vitest` (**48/48** PASS), `ruff` (0 errors on touched files), `test_ippool_console` (`10/10`), `test_share` HTTP tests (`13/13`), `manifest.json` 19-file 1:1 parity (`chunk-page-ippool` only in `dynamicImports`), Playwright 4-quadrant Chromium visual audit (`38` PNGs across 3 roles), `gitleaks` (`0 leaks`), `tether-reviewer` Round 2 **APPROVE**; CI `Share CI` (`49879899698`) & `Share Deploy` (`49879898933`) `success`; `tebi` `.release == 3a60566...`, 7 units `RUNNING`, `34/34` live `https://clash.mangoqwq.com` checks passed; Obsidian Vault commit `b9f610cf6` (`6` files synced, `0` errors on edited docs, `97` governance tests PASS).
