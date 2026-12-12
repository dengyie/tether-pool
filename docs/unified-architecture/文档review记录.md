# IP-Pool + Clash-Share 统一架构文档 — 进入开发前深度 Review 记录

- **时间**：2026-12-13（Asia/Shanghai）
- **输入**：用户同意以 `dengyie/tether-pool` 为主仓库收编 `dengyie/mango-connect`；要求更新文档并深度 review
- **范围**：只改文档与 review 记录；**未**改两个代码仓库、**未**做任何 git 写操作 / 合并
- **基线核对**：
  - tether-pool @ `ecdfb8b`（208 commits）
  - mango-connect @ `3f9949c`（49 commits；首公开提交 `3252ca8` 2026-11-23）
  - workflow：mango-connect `.github/workflows/{ci,deploy}.yml`
  - 手册：`mango-share 订阅分享站运维手册.md`（快照/私有史原文已核对）

## 交付物

| 路径 | 说明 |
|------|------|
| `/workspace/ippool-clash-share-统一架构开发文档.md` | 更新后正文（896 行） |
| `/workspace/ippool-clash-share-统一架构开发文档.v1.md` | 更新前备份 |
| `C:\Users\mango\tmpwork\arch-review\ippool-clash-share-统一架构开发文档.md` | 用户副本（同步后） |
| `C:\Users\mango\tmpwork\arch-review\ippool-clash-share-统一架构开发文档.v1.md` | 用户侧旧副本备份 |
| `/workspace/ippool-clash-share-文档review记录.md` | 本记录 |

## 按决定写入文档的主要修改

1. **主仓库决策**：新增「已决定事项（2026-12-13）」；§0/§1.2/§4.3–4.4/§14/§15 全部改为沿用 `dengyie/tether-pool`，不再新建 `mango-backbone`。
2. **Git 迁入策略重写（§4.4）**：禁止对 tether-pool 做 filter-repo / force push；给出 `git mv` → `pool/` + `git subtree add --prefix=share`（做法 A）及临时克隆 filter-repo + `merge --allow-unrelated-histories`（做法 B）的命令级步骤与注意点。
3. **CI/Deploy 迁移（Phase 1、§10.1、§11）**：对照实际 `deploy.yml`/`ci.yml` 写明 secrets 迁到 tether-pool Environment `production`、`github.repository` 改为 `dengyie/tether-pool`、触发改为 `share/**` paths、打包 `-C share`、先停 mango-connect deploy 再启新流程。
4. **归档/回滚**：仅 archive mango-connect；回滚改为 tether-pool revert + 临时切回 mango-connect 发布。
5. **历史范围**：写明公开快照 49 commits；手册原文「快照发布，私有历史不外推」；私有路径 `/Users/mango/project/sub-share`；是否合入私有史列入 §14。
6. **交叉引用**：原「待决见 §12」全部改为 §14（§12 仍为风险清单）。

## Review 发现并已修进文档的问题（按严重度）

### 高

| 问题 | 依据 | 文档处理 |
|------|------|----------|
| 草案用新建空库 + 双边 filter-repo，违反「保留 tether-pool」决定 | 用户决定 + 原 §4.4 | 重写迁入策略 |
| 草案写 `share/.github/workflows/`；GitHub Actions **只**读根 `.github/workflows/` | GitHub 行为；原目录树 | §4.4 / Phase 1 / 风险清单纠正 |
| share 防泄漏 lint（`mangoqwq.com|/personal/|cfargotunnel`）若扫全仓会误伤 pool | `ci.yml` L89；pool `ingress_usage_bridge.py` 默认 `/personal/sub-share/...`；`clash_importer.py`/`NODE_ONBOARDING.md` 含 mangoqwq | Phase 1 + §12 风险：lint 必须限 `share/` |
| pool 提交会触发 share 生产部署（原 deploy 为 main 上除 md 外任意 push） | `deploy.yml` `paths-ignore` | 改为 `share/**` paths；切换顺序先停旧 deploy |
| 「原两仓库 archive / 删除 monorepo 回滚」会误伤主仓库 | 原 Phase 1 | 改为只 archive mango-connect；revert 回滚 |

### 中

| 问题 | 依据 | 文档处理 |
|------|------|----------|
| share CI 写成 pytest；实为 unittest + vitest | `ci.yml` `unittest discover`；`frontend/package.json` `vitest run` | §2.4 / §13 |
| `?service=backbone` 易误解为 pool 过滤参数 | share `ingress.py` 带该 query；pool `public_entries` 只声明 `limit` | §5.2.1 / §13 |
| 待决问题章节号写错（§12 vs §14） | 原文多处「见 §12」 | 全部改为 §14 |
| mango-connect 公开史范围未写清 | 手册约 L44；`git log` 49 commits / `3252ca8` | 已决定事项 + 引言 + §14.9 |

### 低 / 澄清

| 问题 | 依据 | 文档处理 |
|------|------|----------|
| `PublicBackboneEntry` 字段与手册一致（无 mesh_ip/private_key） | `core/backbone_models.py` | 保持；未改契约示例 |
| `node_tombstones` 存在于 `store_nodes.py` | 代码核实 | 原表清单仍正确 |
| PROFILE_TITLE=`mango-connect` | `share_constants.py` | 保持；品牌改名仍在 §14 |

## 对照代码抽查（结论：文档关键事实基本准确）

- 端口/路径：pool `:9100`/`:9101`；share `:2054`；YAML 源 `airports/mango-clash.yaml`；bridge 默认 log `/personal/sub-share/traffic-ingest.log` — 与代码/手册一致。
- 健康枚举：pool 六态；share `alive/suspect/dead/unmanaged` — 与代码一致。
- 字节方向：bridge `bytes_out=up` / `bytes_in=down` — 与 `ingress_usage_bridge.py` 注释一致。
- Deploy secrets 四件套与 `github.repository == 'dengyie/mango-connect'` — 与 `deploy.yml` 一致。

## 仍待用户决定（§14）

3. NodeExport 方案 A/B/C  
4. node-agent 是否抽到顶层 `agents/`  
5. pool 是否本轮做 CI 自动部署  
6. 对外品牌 / profile-title 是否改名  
7. shared 是否需要非 Python 的 JSON 副本  
8. Backbone 试点扩容时机  
9. **是否合入私有 sub-share 历史**（默认否）  
10. **tether-pool 可见性 vs 原 public share**

## 未做 / 刻意停下的事

- 未修改 `E:\code\tetherpool` / `E:\code\mango-connect` 任何文件
- 未执行 merge / subtree / push / 改 GitHub settings
- 未改 Obsidian vault
