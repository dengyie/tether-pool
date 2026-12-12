# Codex 长期开发任务：tether-pool 收编 mango-connect

把这份文件整体交给 Codex 作为任务说明。它是一个长期任务：Codex 在一个开发分支上按阶段完成全部开发，最后向 `dengyie/tether-pool` 的 `main` 提一个 PR，由审核方 review。

---

## 任务

你是负责实现的开发者。仓库 `dengyie/tether-pool`（本地 `E:\code\tetherpool`）是主仓库。要把 `dengyie/mango-connect`（本地 `E:\code\mango-connect`，公网订阅站 clash-share）合进这个仓库，做成一个 monorepo，但运行时仍然是两个独立服务。

设计依据是本目录下的两份文档，开工前完整读一遍：

- `docs/unified-architecture/统一架构开发文档.md`：目标架构、目录结构、合并步骤、契约、分阶段计划、验收和回滚。文档开头的「已决定事项」D1–D12 是已经定下的决定，必须遵守。
- `docs/unified-architecture/文档review记录.md`：进入开发前 review 发现的问题，都已经改进开发文档。

文档和代码不一致时，以代码现状为准，并在 PR 描述里写明差异。不要为了迎合文档去改动现网行为。

## 已决定事项（不得自行更改）

1. 主仓库是 `dengyie/tether-pool`，不新建仓库，不改仓库名。mango-connect 放进 `share/`，tether-pool 原有根目录内容移到 `pool/`。
2. 不重写 tether-pool 的历史，不对 `main` force push。
3. 只合入 mango-connect 在 GitHub 上的 49 次公开提交。不要合入 Mac 上 `/Users/mango/project/sub-share` 的私有历史。
4. 运行时保持两个独立进程。不要把 pool 和 share 合成一个进程或一个应用。生产部署路径不变：pool 在 `/opt/ip-pool`，share 在 `/personal/sub-share`。
5. 订阅节点来源仍然是 gateway 导出的 `airports/mango-clash.yaml`。不要把 pool 的 `/v1/export/clash` 当作订阅源。
6. 节点导出：Phase 1–2 维持现有 YAML，只把约定写进 `contracts/`；Phase 3 的 gateway 导出 API 属于 gateway 仓库，不在本仓库内，本仓库只准备契约和 share 侧的对接点，并在 PR 里说明 gateway 侧还需要做什么。
7. `node-agent` 留在 `share/scripts/node-agent/`。
8. pool 本轮只加 CI 测试，不做自动部署。
9. 订阅的 `profile-title` 保持 `mango-connect`。
10. `shared/` 只做纯 Python 包。
11. 不扩大 Backbone 试点用户，保持现有试点用户 `mango`。
12. `mangoshare`（`share.mangoqwq.com`）是另一个项目，不在范围内。

## 工作方式

- 从最新的 `origin/main` 新建分支 `codex/unify-monorepo`，所有开发都在这个分支上。不要直接提交或推送到 `main`。
- 合并历史时要保留 mango-connect 的提交历史，按开发文档 §4.4 的做法执行：先把 tether-pool 根目录内容 `git mv` 到 `pool/`，再用 `git subtree add --prefix=share` 导入 mango-connect，或用文档里的做法 B。导入前确认两个本地仓库都已与各自的 `origin/main` 同步；如果不同步，先说明，不要覆盖本地改动。
- Phase 1 会把根目录的 `docs/` 移到 `pool/docs/`。`docs/unified-architecture/` 是整个产品的文档，移动之后要把它放回仓库根目录的 `docs/unified-architecture/`。
- 如果 `docs/unified-architecture/` 在你开始时还不在 `main` 上，就从本地 `C:\Users\mango\tmpwork\arch-review\` 读取同名文档，不要因此停下。
- 按开发文档 §8 的顺序做 Phase 1 → Phase 2 → Phase 3。Phase 4 是可选的，只做其中的代码和文档部分（`shared/health_map.py` 和说明文档），不做 Grafana 看板。Phase 5 里 Obsidian 手册的修改不做。
- 每个阶段单独提交，提交信息写明阶段，例如 `phase 1: ...`。每完成一个阶段，就跑一遍该阶段相关的全部测试，通过后再进入下一阶段。
- 每完成一个阶段，在 `docs/unified-architecture/PROGRESS.md` 里记录：做了什么、测试命令和结果、与文档不同的地方、还没解决的问题。
- 遇到文档没覆盖、而且会影响结果的选择时，选风险最小、可回滚的做法，记进 `PROGRESS.md`，继续往下做，不要停下来等人。

## 各阶段要点

### Phase 1：仓库合并，不改运行时

- 按上面的方式合并，建立 `pool/`、`share/`、`contracts/`、`shared/`。
- `contracts/` 写入现有接口的契约：IngressManifest `GET /v1/backbone/entries`、TrafficIngest `POST /ingest/traffic`、UsageIngest `POST /v1/backbone/usage/ingest`，内容从代码反推，不改行为。
- `shared/` 建包，并把地区别名逻辑复制一份进去。这一阶段 pool 和 share 仍用各自原来的实现。
- GitHub Actions 只读取仓库根目录的 `.github/workflows/`。把 mango-connect 的 `ci.yml` 和 `deploy.yml` 迁到根目录，命名为 `share-ci.yml` 和 `share-deploy.yml`，工作目录和路径都改到 `share/` 下。
- 新增根目录 `pool-ci.yml`，在 `pool/**`、`shared/**`、`contracts/**` 变化时运行 pool 的 pytest。只跑测试，不部署。
- share 的防泄漏检查（拒绝 `mangoqwq.com`、`/personal/`、`cfargotunnel`）只能检查 `share/`，并保留原来对 tests 和 `.github` 的豁免。pool 里本来就有这些字符串，扫全仓会误伤。
- `share-deploy.yml` 只在 `share/**` 或 share 相关 workflow 变化时触发，避免 pool 的提交触发 share 的生产部署。仓库判断改成 `dengyie/tether-pool`。打包从 `share/` 目录取 `src`、`scripts`、`assets/brand`，产物内部结构必须仍是 `src/`、`scripts/`、`assets/brand/`。
- 为了避免合并进 `main` 的那一刻就触发 share 生产部署，而此时 tether-pool 上的部署 secrets 可能还没配好，`share-deploy.yml` 默认不启用自动部署：自动触发条件先关掉，只保留手动 `workflow_dispatch`，并在文件顶部注释里写明切换步骤。切换由人在 secrets 配好、并停用 mango-connect 的 deploy 之后手动完成。
- 根目录 README 说明新的目录结构、两个服务仍然独立部署、生产路径不变，以及 mango-connect 只带入了 49 次公开提交。
- 验收：pool 的 pytest 在 `pool/` 下通过；share 的 unittest 和前端 vitest、构建检查在 `share/` 下通过；从 `share/` 打出的发布包结构和现在 CI 的产物一致。

### Phase 2：计量改为 share 主动推送

- 按开发文档 Phase 2 实现 `share/src/usage_outbox.py`，复用 pool 现有的 `POST /v1/backbone/usage/ingest`，用确定性的 `batch_id` 保证幂等。
- 用环境变量开关控制，默认关闭，关闭时行为和现在完全一样。
- 失败只重试，绝不回滚 share 已经写入的用量。
- 保留现有的日志桥 `ingress_usage_bridge.py`，只加弃用提示，不删除。停用桥是上线后观察一段时间再做的运维操作，不在这个 PR 里执行。
- 补上双写不重复计数的测试。

### Phase 3：共享库与契约加固

- pool 和 share 改为使用 `shared/` 里的地区别名实现，并补上防止两边别名不一致的回归测试。
- IngressManifest 增加版本标识，share 启动时探测一次清单，失败只记日志，不阻止启动。
- gateway 导出 API 不在本仓库，按「已决定事项」第 6 条处理。

## 禁止事项

- 不推送 `main`，不 force push，不重写历史，不合并 PR。
- 不修改 GitHub 仓库设置，不配置或读取 secrets，不停用或启用任何 workflow，不归档 mango-connect。
- 不连接生产服务器 tebi，不执行部署，不改 crontab，不重启服务。
- 不提交任何密钥、token、密码、生产数据库或状态文件。
- 不改 Obsidian 笔记。
- 不删除现有测试来让检查通过，不跳过失败的测试。

## 完成标准

- `codex/unify-monorepo` 分支上完成 Phase 1–3，以及 Phase 4 的代码和文档部分。
- pool pytest、share unittest、share 前端类型检查、测试和构建、lint 全部通过。在 PR 描述里贴出每条命令和结果。
- `docs/unified-architecture/PROGRESS.md` 记录了每个阶段的结果。
- 向 `dengyie/tether-pool` 的 `main` 提一个 PR，标题为 `Unify tether-pool and mango-connect into one monorepo`。PR 描述包括：各阶段做了什么、测试结果、与设计文档的差异、需要人工完成的上线步骤（配置 tether-pool 的 `production` 环境 secrets、停用 mango-connect 的 deploy、启用 `share-deploy.yml` 的自动触发、验证部署、归档 mango-connect）、已知风险和回滚方法。
- 提 PR 后停止，等待 review。review 提出修改意见后，在同一个分支上修改并推送，不要另开 PR。
