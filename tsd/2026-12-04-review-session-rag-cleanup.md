# 技术规格说明书：清理复盘会话的构建与问答逻辑

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-04 |
| 变更窗口 | 2026-12-04 |
| 前置说明书 | `tsd/2026-12-04-crm-entity-index-retire.md` |
| 对应 FSD | `fsd/2026-12-04-review-session-rag-cleanup.md` |
| 关联服务 | backend |
| 关联功能模块 | rag/crm |

用户可见行为见对应 FSD。没有新表、迁移或权限。

## 1. 代码落点

删除 `backend/app/rag/datasource/review.py`、`review_format.py`、`backend/app/rag/chat/review/`，以及只给复盘和 CRM 实体建图谱用的 `backend/app/rag/indices/knowledge_graph/crm/`。

`ChatFlow` 遇到复盘会话类型时仍直接返回已停用，不再进入原来的意图识别和取数流程。`index_review_session_data` 仍只返回跳过。问答接口仍返回 410，建索引接口仍返回跳过。

删除只覆盖这条链路的 `backend/tests/test_review_qa_guardrails.py`。停用测试改为只断言建索引任务跳过。

## 2. 这次不改

- 不改复盘页面的指标、快照、洞察、预测重算和通知。
- 不改历史向量、图谱和文档数据。
- 不改通用文档和 playbook 的索引。
