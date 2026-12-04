# CloudSubscribe

MoviePilot V2 的 115 磁力离线订阅插件。宿主入口在 `__init__.py`，三个动漫搜索源共用 `search/pipeline.py`，持久化任务与订阅状态对接位于 `core/offline.py` 和 `core/subscription_sync.py`。配置和历史沿用原 SQLite 数据库。

Vue 源码位于 `frontend/cloudsubscribe`，使用 Node 22 和 pnpm 10.25.0 构建。发布包从 `dist/assets` 加载模块联邦入口。插件版本、清单版本及最新历史条目需同步更新。

[使用说明](../../docs/cloudsubscribe.md)
