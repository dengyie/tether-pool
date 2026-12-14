# Share 发布切换说明（已完成切换）

> **状态更新（2026-12-14）**：`dengyie/mango-connect` 已正式归档（`isArchived=true`），
> `dengyie/tether-pool` 的 `production` Secrets 与 `Share Deploy`（已验证并毕业为
> `share/**` + `shared/**` push 自动触发 + `Share CI` 门禁）均已上线，
> `/personal/sub-share/ci/ci-deploy.sh` 已与 `share/scripts/ci-deploy.sh` 对齐，
> `SHARE_POOL_FEED=1` 与 `SHARE_USAGE_OUTBOX=1` 已启用。以下保留初始切换规程作审计存档。

这份说明记录最初的发布切换规程。初始基线为
`dengyie/tether-pool` `main` 合并提交
`4b04b2e79ef9ae7f0ce24b798b794e773307b36d`，其中的 mango-connect 上游
版本是 `556adee6b3f85252a7b4f8d96ddc8a450f4b5f9b`。

在 mango-connect 的部署 workflow 停用之前，不要从 tether-pool 部署
share。两边同时发布会让旧仓库覆盖新仓库已经发布的版本。切换验证完成
之前，根目录 `.github/workflows/share-deploy.yml` 继续只保留
`workflow_dispatch`；不要给它增加 push 触发器。

## 切换步骤

1. **确认上游没有更新。**

   在开始本次切换前，从 `dengyie/mango-connect` 获取 `main`，记录完整
   commit SHA，并确认它仍为
   `556adee6b3f85252a7b4f8d96ddc8a450f4b5f9b`。如果 `main` 已经前进，
   停止切换，先把后续公开提交按时间顺序移植到 tether-pool 并重新做发布
   前核对。

2. **由操作者配置 tether-pool 的 production secrets。**

   在 `dengyie/tether-pool` 的 GitHub Environment `production` 中配置：

   - `DEPLOY_SSH_HOST`
   - `DEPLOY_SSH_KEY`
   - `DEPLOY_SSH_KNOWN_HOSTS`
   - `DEPLOY_PUBLIC_URL`

   只填入原部署系统保存的值或按现有 forced-command 重新生成并登记的值。
   不要把任何 secret 值写入仓库、issue、PR、日志或本文件。确认四项变量均
   已保存后再继续。

3. **先停用 mango-connect 的 deploy workflow。**

   在 `dengyie/mango-connect` 的 GitHub Actions 设置中禁用原 deploy
   workflow，并确认它不会再响应 push 或手动运行。保留仓库内容和历史，
   不要在这一步归档仓库。

4. **在 tether-pool 手动部署 share。**

   在 `dengyie/tether-pool` 的 Actions 页面选择根目录的 **Share Deploy**，
   使用 `workflow_dispatch`，从包含本次发布 SHA 的 `main` 运行。一次
   `workflow_dispatch` 会同时启动 Share CI 检查和部署；deploy job 通过
   `needs: verify` 自动等待 Share CI gate 完成。不要修改 workflow 文件来
   绕过 gate，也不要用 push 触发部署。

5. **检查服务状态和公开 `/login`。**

   等待部署脚本完成 health gate，然后在目标主机上查看 share 服务及
   `relay-meter` 状态。通过 `DEPLOY_PUBLIC_URL/login` 检查公开入口返回
   HTTP 200，并确认响应内容不泄漏内部路径或 secret。检查 share 的状态目录
   和历史数据仍在 `/personal/sub-share`，pool 仍在 `/opt/ip-pool`。

6. **健康后再归档 mango-connect。**

   只有服务状态和公开 `/login` 均健康、且人工确认新版本已经服务用户后，
   才把 `dengyie/mango-connect` 标记为只读 archive。tether-pool 保持可写，
   不要归档 tether-pool，也不要删除任何仓库或生产状态目录。

7. **回滚。**

   如果部署或健康检查失败，先重新启用 `dengyie/mango-connect` 的 Deploy
   workflow；如果这时 mango-connect 已经归档，先取消归档。然后在
   mango-connect 的 `main` 上用 `workflow_dispatch` 手动运行一次 Deploy，
   让旧仓库恢复发布路径。只重新启用 workflow 不会自动重新部署。回滚时不要
   删除 tether-pool，不要 force push，不要重写历史，也不要修改生产状态文件。
   修复新仓库问题后，重新从第 1 步确认上游版本。

## 切换边界

- 操作者负责 secrets、workflow 开关、手动 dispatch、服务检查和仓库归档。
- 本仓库的 `SHARE_USAGE_OUTBOX` 默认关闭；切换时不要设置为 `1`，也不要
  停用现有日志桥。
- 订阅节点仍来自 gateway 的
  `/personal/clash/airports/mango-clash.yaml`；不要改用 pool 的
  `/v1/export/clash`。
- `profile-title` 仍为 `mango-connect`，Backbone 试点用户仍为 `mango`。
- 生产代码路径保持不变：pool 为 `/opt/ip-pool`，share 为
  `/personal/sub-share`。
- 生产上的接收脚本 `/personal/sub-share/ci/ci-deploy.sh` 不在发布包里，发布
  不会更新它。`share/scripts/ci-deploy.sh` 与 mango-connect 的版本不同，
  切换期间不要手工安装它，除非另行评审。
- Share Deploy 在本次切换验证完成前只允许 `workflow_dispatch`；自动 push
  触发属于后续单独变更，不能在本次切换中打开。
