# 统一仓库（草稿）

> 这是待用户审阅的草稿。审阅完成前不要把本文写入 Obsidian 原文。

主仓库是 `dengyie/tether-pool`。仓库内的 `pool/` 和 `share/` 仍然是两个
独立进程：pool 运行在 `/opt/ip-pool`，share 运行在 `/personal/sub-share`。

share 的订阅节点来源仍是 gateway 的
`airports/mango-clash.yaml`，不要改用 pool 的 `/v1/export/clash`。订阅的
`profile-title` 保持 `mango-connect`，Backbone 试点用户保持 `mango`。

在切换验证完成前，share 发布 workflow 只允许使用 `workflow_dispatch`。发布
切换按仓库中的
[`docs/unified-architecture/SHARE_CUTOVER.md`](SHARE_CUTOVER.md) 执行：先确认
mango-connect `main` 没有新的公开提交，再配置发布环境并停用旧 deploy，之后
从 tether-pool 手动部署 share，检查服务和公开入口，健康后再归档 mango-connect。

如果需要回滚，重新启用 mango-connect 的 Deploy，并在 mango-connect 的 `main`
上手动运行一次 Deploy；不要删除或归档 tether-pool。若 mango-connect 已经归档，
先取消归档再执行回滚。
