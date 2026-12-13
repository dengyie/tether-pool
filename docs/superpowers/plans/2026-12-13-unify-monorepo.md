# Unify tether-pool and mango-connect into one monorepo Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preserve the existing tether-pool history while importing the 49 public mango-connect commits under `share/`, documenting the existing service contracts, adding the shared Python package and health mapping, and introducing safe CI/deploy boundaries for the two independently running services.

**Architecture:** The repository remains `dengyie/tether-pool`; the current root becomes `pool/`, and mango-connect becomes `share/`. `pool` and `share` retain separate entrypoints, state directories, deployment paths, and failure domains. `contracts/` records existing HTTP/file contracts, while `shared/mango_shared` contains pure Python logic introduced only where the phase permits it.

**Tech Stack:** Python 3.10+, FastAPI/pytest for pool, stdlib `unittest` and PyYAML for share, React/Vite/Vitest for share frontend, Git subtree history import, GitHub Actions YAML, OpenAPI YAML.

## Global Constraints

- Keep `dengyie/tether-pool` as the main repository; do not rewrite its history, force-push, merge a PR, deploy, or change repository settings.
- Import only the 49 commits reachable from public `dengyie/mango-connect` `github/main`; never import `/Users/mango/project/sub-share` private history or uncommitted files.
- Keep two independent runtime services and production paths `/opt/ip-pool` and `/personal/sub-share`.
- Keep the subscription source at gateway `/personal/clash/airports/mango-clash.yaml`; do not replace it with pool `/v1/export/clash`.
- Keep `node-agent` under `share/scripts/node-agent/`, `PROFILE_TITLE` as `mango-connect`, and Backbone pilot users unchanged (`mango`).
- `shared/` is a pure Python package. Phase 4 is limited to `shared/health_map.py` and documentation; do not create a Grafana dashboard.
- Do not modify the Obsidian vault or production hosts, crontabs, secrets, databases, or running services.
- Use UTF-8 without BOM for all written files, and record each phase's work, commands, results, differences, and unresolved issues in `docs/unified-architecture/PROGRESS.md`.

---

### Task 1: Establish the monorepo filesystem and public share history

**Files:**
- Create/modify: all existing repository paths moved under `pool/`
- Create: `share/` from public `github/main` history
- Preserve: root `.gitignore`, `.gitattributes`, and root `.github/` location

**Interfaces:**
- Produces a branch with `pool/` containing the exact tether-pool tree and `share/` containing the public mango-connect snapshot with its 49-commit ancestry.

- [ ] **Step 1: Verify both source tips before mutation**

```bash
git fetch origin
git rev-parse origin/main
git -C /Users/mango/project/sub-share rev-parse github/main
git -C /Users/mango/project/sub-share rev-list --count github/main
```

Expected: tether-pool is at the fetched `origin/main`; public share tip is `3f9949c`; public count is `49`. The local share checkout may be dirty and must not be used as an import source.

- [ ] **Step 2: Move the current root tree into `pool/`**

```bash
mkdir pool
git mv adapters api config core demo.py deploy docs gateway pytest.ini requirements.txt scripts start.sh tests web README.md README.zh-CN.md pool/
```

Keep root `.gitignore`, `.gitattributes`, and any existing root `.github/` directory at the root. Do not move ignored data or `.git`.

- [ ] **Step 3: Import public mango-connect history under `share/`**

```bash
git remote add mango-connect https://github.com/dengyie/mango-connect.git
git fetch mango-connect main
git subtree add --prefix=share mango-connect/main -m "chore(monorepo): import mango-connect public history under share/"
```

Expected: `git log --oneline -- share | head` shows mango-connect commits, and no local private files such as `owner_feed.py` enter `share/`.

- [ ] **Step 4: Confirm runtime entrypoints and production paths are still present**

```bash
test -f pool/api/server.py
test -f pool/start.sh
test -f share/src/server.py
test -f share/scripts/node-agent/agent.py
rg -n '/opt/ip-pool|/personal/sub-share|mango-clash.yaml|PROFILE_TITLE' pool share
```

- [ ] **Step 5: Commit the physical merge**

```bash
git add -A
git commit -m "chore(monorepo): move pool and import share history"
```

### Task 2: Add Phase 1 contracts, shared scaffold, progress log, and root documentation

**Files:**
- Create: `contracts/openapi/ingress-manifest.v1.yaml`
- Create: `contracts/openapi/traffic-ingest.v1.yaml`
- Create: `contracts/openapi/usage-push.v1.yaml`
- Create: `contracts/openapi/node-export.v1.yaml`
- Create: `contracts/examples/ingress-manifest.v1.json`
- Create: `contracts/examples/traffic-ingest.v1.json`
- Create: `contracts/examples/usage-push.v1.json`
- Create: `contracts/README.md`
- Create: `shared/mango_shared/__init__.py`, `shared/mango_shared/region.py`, `shared/mango_shared/bytes_dir.py`, `shared/mango_shared/versioning.py`
- Create: `shared/tests/test_region.py`, `shared/tests/test_bytes_dir.py`, `shared/tests/test_versioning.py`
- Create: `shared/README.md`
- Create/modify: root `README.md`, root `CONTRACTS.md`
- Create: `docs/unified-architecture/PROGRESS.md`

**Interfaces:**
- `mango_shared.region.canonical_region(value: str | None) -> str` and `regions_match(requested, actual) -> bool` mirror the current pool behavior without changing pool/share imports in Phase 1.
- Contracts describe current routes and fields, using fake example credentials/hosts only.

- [ ] **Step 1: Add failing shared behavior tests**

```python
def test_canonical_region_aliases():
    assert canonical_region("United-States") == "us"
    assert canonical_region("Hong Kong") == "hk"

def test_us_generic_matches_subregions():
    assert regions_match("usa", "us-west")
    assert not regions_match("us-east", "us-west")
```

- [ ] **Step 2: Implement the copied region alias table and pure helpers**

Copy the current `pool/core/storage_base.py` alias mapping and US subregion semantics into `shared/mango_shared/region.py`; keep the implementation dependency-free and add a comment that Phase 3 will switch both services to it.

- [ ] **Step 3: Add byte-direction and version helpers**

Expose `usage_payload(up, down) -> {"bytes_out": up, "bytes_in": down}` and `parse_contract_version(value) -> (name, major)` with strict non-secret, deterministic behavior. Test empty/invalid versions and the locked `up/down` mapping.

- [ ] **Step 4: Write contract schemas from current code**

Document `GET /v1/backbone/entries`, `POST /ingest/traffic`, `POST /v1/backbone/usage/ingest`, and the Phase 1 YAML NodeExport source contract. Include auth names, stale-cache behavior, idempotency, byte direction, and forbidden public fields. Do not alter service code.

- [ ] **Step 5: Write root product documentation and progress baseline**

Explain the two packages, independent processes, production paths, public 49-commit import scope, gateway YAML source, CI boundaries, and rollback approach. Start `PROGRESS.md` with Phase 0 verification and the exact source revisions.

- [ ] **Step 6: Run focused tests and commit Phase 1 foundation**

```bash
python3 -m unittest discover -s shared/tests -v
python3 - <<'PY'
import pathlib, yaml
for p in pathlib.Path('contracts/openapi').glob('*.yaml'):
    yaml.safe_load(p.read_text(encoding='utf-8'))
print('contract YAML parse: ok')
PY
git add README.md CONTRACTS.md contracts shared docs/unified-architecture/PROGRESS.md
git commit -m "feat(phase1): document contracts and add shared foundation"
```

### Task 3: Migrate share CI and guarded manual deployment workflow

**Files:**
- Create: `.github/workflows/share-ci.yml`
- Create: `.github/workflows/share-deploy.yml`
- Create: `.github/workflows/pool-ci.yml`
- Remove from `share/`: nested `.github/workflows/ci.yml`, `.github/workflows/deploy.yml`
- Modify: `docs/unified-architecture/PROGRESS.md`

**Interfaces:**
- `share-ci.yml` runs share unittest, frontend typecheck/test/build, static bundle diff, ruff, shell syntax, and share-only production identifier lint.
- `share-deploy.yml` is manual-only in this PR (`workflow_dispatch`); its future push trigger is documented in comments and restricted to `share/**` plus share workflows.
- `pool-ci.yml` runs pool pytest only when `pool/**`, `shared/**`, or `contracts/**` changes and never deploys.

- [ ] **Step 1: Copy and edit the public workflows**

Set `working-directory: share` / `share/frontend`, `cache-dependency-path: share/frontend/package-lock.json`, `git diff --exit-code share/src/ui/static`, `ruff check --select F,E9 share/src`, and `for f in share/scripts/*.sh; do bash -n "$f"; done`.

- [ ] **Step 2: Restrict leak lint to share tracked files**

Use `git ls-files -- 'share/:!share/tests' ':!.github'` or an equivalent pathspec that excludes only share tests and root workflow files. The command must not scan pool, because pool legitimately contains `/personal/` and other operational strings.

- [ ] **Step 3: Add a manual-only deployment workflow**

Preserve the deploy receiver protocol and tarball contents with:

```bash
tar -czf release.tar.gz --owner=0 --group=0 --sort=name \
  --exclude='__pycache__' --exclude='*.pyc' \
  -C share src scripts assets/brand
```

Use `github.repository == 'dengyie/tether-pool'`, `workflow_dispatch` only, and a top comment that explains the later sequence: configure `production` secrets, disable the old mango-connect workflow, enable the push paths, manually verify health, then archive mango-connect.

- [ ] **Step 4: Add root pool CI**

Run `pytest -q` from `pool/`, with `paths: [pool/**, shared/**, contracts/**]`. Do not add deployment steps or read secrets.

- [ ] **Step 5: Validate workflow YAML and package layout**

```bash
python3 - <<'PY'
import pathlib, yaml
for p in pathlib.Path('.github/workflows').glob('*.yml'):
    yaml.safe_load(p.read_text(encoding='utf-8'))
print('workflow YAML parse: ok')
PY
mkdir -p /tmp/share-release-check
tar -czf /tmp/share-release-check/release.tar.gz --owner=0 --group=0 --sort=name -C share src scripts assets/brand
tar -tzf /tmp/share-release-check/release.tar.gz | awk -F/ 'NF {print $1}' | sort -u
```

Expected top-level archive entries are exactly `assets`, `scripts`, and `src`.

- [ ] **Step 6: Record Phase 1 results and commit**

Run the Phase 1 pool/share checks available in the environment, record pass/fail and any dependency limitation in `PROGRESS.md`, then commit:

```bash
git add .github/workflows docs/unified-architecture/PROGRESS.md share/.github
git commit -m "ci(phase1): isolate pool and share workflows"
```

### Task 4: Implement Phase 2 share usage outbox and bridge deprecation

**Files:**
- Create: `share/src/usage_outbox.py`
- Create: `share/tests/test_usage_outbox.py`
- Modify: `share/src/traffic_ingest.py`, `share/src/server.py`
- Modify: `pool/scripts/backbone/ingress_usage_bridge.py`
- Modify: `contracts/openapi/usage-push.v1.yaml`, `contracts/examples/usage-push.v1.json`
- Modify: `docs/unified-architecture/PROGRESS.md`

**Interfaces:**
- `usage_outbox.enqueue(state_dir, node, updates, batch_id) -> Path` writes durable pending JSON only when `SHARE_USAGE_OUTBOX=1`.
- `usage_outbox.flush(config, post=...) -> FlushResult` retries failed batches, removes successful batches, and never edits share quota counters.
- Batch IDs are deterministic from node, normalized updates, and the source ingest batch ID; duplicate bridge/outbox delivery is accepted by pool idempotency.

- [ ] **Step 1: Write failing outbox tests**

Cover default-off behavior, deterministic IDs regardless of update order, durable retry after a simulated HTTP failure, successful removal, and a double-delivery fixture that confirms the same `batch_id` is sent twice without changing the local user counter twice.

- [ ] **Step 2: Implement the outbox with atomic files and environment gating**

Use the existing `store_io` atomic write/lock patterns. Read `SHARE_USAGE_OUTBOX_DIR` from the environment, default below the share state directory, and use `IP_POOL_BACKBONE_API_BASE` plus the existing token variable for POSTs. Keep network errors as pending files and log them.

- [ ] **Step 3: Hook enqueue after successful `traffic_ingest.add_usage`**

Preserve the existing response and quota behavior. Enqueue only backbone-relevant records; the local successful write remains authoritative if enqueue fails.

- [ ] **Step 4: Add a safe worker entrypoint and metrics counters**

Expose a small callable used by server startup or an operator command, with `outbox_pending` and `bridge_skipped_duplicate` counters/log lines. Do not start a new mandatory process when the flag is off.

- [ ] **Step 5: Deprecate the pool bridge without removing it**

Add a clear warning to `ingress_usage_bridge.py` help/startup output that the share outbox is the future path; retain all current CLI behavior and `--dry-run`.

- [ ] **Step 6: Run Phase 2 tests and commit**

```bash
(cd share && python3 -m unittest discover -s tests -v)
(cd pool && pytest -q)
git add share pool/scripts/backbone/ingress_usage_bridge.py contracts docs/unified-architecture/PROGRESS.md
git commit -m "feat(phase2): add opt-in usage push outbox"
```

### Task 5: Switch both services to the shared region package and harden manifest versioning

**Files:**
- Modify: `shared/mango_shared/region.py`, shared tests
- Modify: `pool/core/storage_base.py`, pool imports/tests
- Modify: `share/src/ingress.py`, share imports/tests
- Modify: `share/src/server.py` or startup path for one-time manifest probe
- Modify: `contracts/openapi/ingress-manifest.v1.yaml`
- Modify: `docs/unified-architecture/PROGRESS.md`

**Interfaces:**
- Both services import `mango_shared.region` from a stable monorepo path; compatibility aliases remain where existing callers import `core.storage_base`.
- Ingress responses accept `X-Contract-Version: ingress-manifest.v1`; unknown optional fields retain current safe filtering behavior.
- Share performs one best-effort manifest probe at startup, logging a warning on failure while continuing to serve cached or ordinary subscriptions.

- [ ] **Step 1: Add cross-service alias regression tests**

Run the same alias table through pool and share call sites, asserting `us/usa/united-states`, `hk/hongkong`, and explicit US subregions have identical results. Add a deliberate unknown-region case that remains unchanged.

- [ ] **Step 2: Move imports to `mango_shared.region` with compatibility wrappers**

Ensure the package is importable from pool tests and share tests without installing a non-Python service dependency. Keep `core.storage_base` exports stable for existing pool code.

- [ ] **Step 3: Add manifest version header and startup probe**

Have the share client read and log the version header once at startup; probe failures are logged and swallowed. Do not block startup or change the gateway YAML subscription source.

- [ ] **Step 4: Run both suites and commit Phase 3**

```bash
(cd pool && pytest -q)
(cd share && python3 -m unittest discover -s tests -v)
python3 -m unittest discover -s shared/tests -v
git add pool share shared contracts docs/unified-architecture/PROGRESS.md
git commit -m "feat(phase3): share region logic and version manifest contracts"
```

### Task 6: Add Phase 4 health mapping documentation and complete readiness checks

**Files:**
- Create: `shared/mango_shared/health_map.py`
- Create: `shared/tests/test_health_map.py`
- Modify: `shared/README.md`, `CONTRACTS.md`, `docs/unified-architecture/PROGRESS.md`
- Create/modify: root `README.md` and PR notes as needed

**Interfaces:**
- `map_share_health(value) -> str` maps `alive -> healthy`, `suspect -> degraded`, `dead -> dead`, `unmanaged -> disabled`.
- `map_pool_health(value) -> str` documents the reverse approximation and preserves `half_open` / `unprobed` semantics without changing either service state machine.

- [ ] **Step 1: Write mapping tests**

Test every documented state, unknown-state rejection/default, and the explicit note that mapping is diagnostic terminology rather than a shared state machine.

- [ ] **Step 2: Implement the pure mapping module and docs**

Keep it dependency-free and do not wire it into runtime behavior. Document probe-path differences and the Phase 4 scope limit.

- [ ] **Step 3: Run complete verification before claiming readiness**

```bash
(cd pool && pytest -q)
(cd share && python3 -m unittest discover -s tests -v)
(cd share/frontend && npm run typecheck && npm test && npm run build)
python3 -m unittest discover -s shared/tests -v
python3 -m compileall -q pool share shared
```

Record exact outputs and any environment-only skips in `PROGRESS.md`.

- [ ] **Step 4: Commit Phase 4 and inspect the final diff**

```bash
git add shared docs/unified-architecture/PROGRESS.md README.md CONTRACTS.md
git commit -m "feat(phase4): document shared health mapping"
git status --short --branch
git log --oneline --decorate --max-count=8
```

### Task 7: Prepare the reviewable PR without merging or deploying

**Files:**
- Modify: `docs/unified-architecture/PROGRESS.md` if final verification changes it
- Modify: root README/CONTRACTS only if final diff review finds an omission

**Interfaces:**
- Branch `codex/unify-monorepo` contains separate phase commits and is ready to push and open a PR titled `Unify tether-pool and mango-connect into one monorepo`.

- [ ] **Step 1: Review commit scope and history provenance**

```bash
git diff --stat origin/main...HEAD
git log --oneline --graph --decorate origin/main..HEAD
git log --format='%H %s' -- share | tail -50
```

Confirm no private share commit, secret, state file, production deployment action, Obsidian edit, or main rewrite is present.

- [ ] **Step 2: Prepare PR description**

Include Phase 1–4 behavior, exact test commands/results, source/document differences, manual launch steps for production secrets and workflow switching, validation and archive steps, known risks, and revert-based rollback. State that gateway NodeExport work remains outside this repository.

- [ ] **Step 3: Push branch and open the PR**

Only after fresh verification, push `codex/unify-monorepo` and create the requested PR. Do not merge it; stop and wait for review.
