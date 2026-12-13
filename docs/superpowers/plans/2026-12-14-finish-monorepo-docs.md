# Finish Monorepo Documentation Closeout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Close the remaining monorepo documentation gaps after PR #3 without changing runtime code, workflows, secrets, production state, or Obsidian.

**Architecture:** Work from the latest `origin/main` on `codex/finish-monorepo-docs`. Keep `pool/` and `share/` documented as independent processes and preserve the existing manual-only Share Deploy workflow. Record all operational actions that require an operator or another repository instead of executing them.

**Tech Stack:** Markdown documentation, Git, existing Python and frontend verification commands.

## Global Constraints

- Main repository remains `dengyie/tether-pool`; do not rewrite history, force push, merge, or push `main`.
- `mango-connect/main` must remain at `556adee6b3f85252a7b4f8d96ddc8a450f4b5f9b`; if it advances, port every public commit with `git cherry-pick -x -Xsubtree=share` before continuing.
- Do not modify runtime code, tests, `.github/workflows/`, secrets, production services, or the Obsidian vault.
- Preserve gateway `airports/mango-clash.yaml`, `profile-title=mango-connect`, Backbone pilot `mango`, and production paths `/opt/ip-pool` and `/personal/sub-share`.

---

### Task 1: Correct release-cutover operator instructions

**Files:**
- Modify: `docs/unified-architecture/SHARE_CUTOVER.md`

**Interfaces:**
- Consumes the existing Share Deploy workflow contract (`verify` then `deploy` via `needs: verify`).
- Produces operator instructions that accurately describe one `workflow_dispatch`, explicit rollback redeployment, and the production receiver script boundary.

- [ ] **Step 1: Replace the step-4 gate wording**

Change the instruction to say that one `workflow_dispatch` starts both verification and deployment; the deploy job waits automatically through `needs: verify`; do not change the workflow to bypass the gate.

- [ ] **Step 2: Make rollback executable**

State that rollback requires re-enabling mango-connect Deploy and then manually running Deploy once on mango-connect `main`; if mango-connect is archived, unarchive it first. Explain that re-enabling alone does not redeploy.

- [ ] **Step 3: Document the receiver script boundary**

Add that `/personal/sub-share/ci/ci-deploy.sh` is not included in the release archive and is not updated by a release. State that `share/scripts/ci-deploy.sh` differs from mango-connect's version and must not be installed manually during cutover without separate review.

- [ ] **Step 4: Refresh the document baseline**

Update the referenced tether-pool baseline to the PR #3 merge commit `4b04b2e79ef9ae7f0ce24b798b794e773307b36d` while retaining the upstream mango-connect SHA.

### Task 2: Make the share README monorepo-aware

**Files:**
- Modify: `share/README.md`

**Interfaces:**
- Consumes the monorepo checkout layout.
- Produces a Quick start that clones `dengyie/tether-pool` and executes from `share/`, while preserving all existing path, port, profile, and environment defaults.

- [ ] **Step 1: Update the Quick start checkout commands**

Use:

```bash
git clone https://github.com/dengyie/tether-pool.git
cd tether-pool/share
```

- [ ] **Step 2: Add the historical repository note**

Keep a short sentence explaining that this service was originally published in `dengyie/mango-connect`; describe it as historical context rather than the current development or release entry point.

### Task 3: Add the Obsidian chapter draft and progress record

**Files:**
- Create: `docs/unified-architecture/OBSIDIAN_统一仓库章节草稿.md`
- Modify: `docs/unified-architecture/PROGRESS.md`

**Interfaces:**
- The draft is a reviewable handoff for a later Obsidian edit and contains no credentials or production state.
- The progress entry records corrections, README closeout, draft creation, and every operator or external-repository item that remains outstanding.

- [ ] **Step 1: Write the draft chapter**

Start with a clear draft disclaimer. Include the main repository, two-process model, production paths, gateway source, profile title, manual-only Share Deploy rule, a link/reference to `SHARE_CUTOVER.md`, and rollback behavior that re-enables mango-connect Deploy without deleting tether-pool.

- [ ] **Step 2: Append the closeout entry**

Record that the 26-module wording was corrected to 25, the cutover instructions were clarified, the share Quick start now points to the monorepo, and the draft was added. Record the current mango-connect SHA and separately list pending operator/other-repository work: production secrets, disable-then-dispatch cutover and health checks before archive, 48-hour production reconciliation before log-bridge shutdown, Gateway NodeExport API, D8 pool auto-deploy, Phase 4 Grafana scope, and Obsidian review.

### Task 4: Verify and publish the documentation-only PR

**Files:**
- No additional source files.

- [ ] **Step 1: Run the required verification in order**

Run the full pool pytest, share unittest suite, standalone usage-outbox test, frontend typecheck, frontend tests, frontend build, shared tests, compileall, and `git diff --check`; keep frontend build separate from share tests.

- [ ] **Step 2: Review the diff and forbidden paths**

Confirm only documentation and the plan file changed; confirm no workflow, runtime, test, secret, state, or Obsidian files changed.

- [ ] **Step 3: Commit and push the feature branch**

Commit the documentation changes, push `codex/finish-monorepo-docs` without force, and create PR `Finish monorepo documentation closeout without deploying` against `main`. Include the upstream SHA, changed documents, pending operator work, verification results, and explicit statements that no deployment, workflow, secrets, or Obsidian changes were made.
