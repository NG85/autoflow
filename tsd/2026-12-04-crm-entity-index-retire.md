# 技术规格说明书：停用 CRM 实体和复盘会话的知识图谱与问答

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-04 |
| 变更窗口 | 2026-12-04 |
| 前置说明书 | `tsd/2026-10-10-autoflow-baseline.md` |
| 对应 FSD | `fsd/2026-12-04-crm-entity-index-retire.md` |
| 关联服务 | backend |
| 关联功能模块 | rag/crm |

用户可见行为见对应 FSD。没有新表、迁移或权限，也不删除外部库里的物理表。已有 chunks、entities、relationships 不删除。

## 1. 代码落点

`CRM_DAILY_TASK_ENABLED` 仍可读，但 `backend/app/celery.py` 不再注册 `create_crm_daily_datasource`。任务函数直接返回跳过结果，避免旧 beat 消息落到未知任务。

`CRMDataSource.load_documents` 不再查询客户、商机等表。`import_documents_from_kb_datasource` 遇到数据源类型 `crm` 时直接返回。`ReviewDataSource.load_documents` 和 `index_review_session_data` 不再生成复盘文档，也不再串联向量和图谱任务。`POST /crm/review/sessions/{session_id}/build-index` 在会话存在时返回跳过，不调用任务。

实体和复盘文档、chunk、图谱节点和关系的向量或知识图谱任务遇到这些元数据时跳过。判定在 `backend/app/rag/crm_entity_index.py`：全部 `CrmDataType`，以及类别为 `crm` 的记录。`build_crm_graph_index_for_document` 只把已有 chunk 标成跳过，不再调用图谱构建。

管理端重试和补建查询不再选出这些文档。失败重试、playbook 补建、chunk/实体/关系向量补建，以及 CRM 图谱补建都排除它们。

普通问答不再调用 `get_user_crm_authority`。`ChunkFusionRetriever` 和 `KnowledgeGraphFusionRetriever` 在融合结果上丢掉 CRM 实体和复盘命中。`POST /crm/review/sessions/{session_id}/chat` 与 `POST /crm/review/sessions/{session_id}/build-index` 都标了 `deprecated=True`，OpenAPI 显示为废弃，以后会下线。问答返回 410，文案提示切换到新的 Sia 对话中进行相关问答，不创建对话、不检索、不计费。建索引在会话存在时返回跳过。

## 2. 实体模型

删除 `crm_orders.py`、`crm_payment_plans.py`、`crm_contacts.py`、`crm_sales_activities.py`。合同字段原先在 `crm_orders`，没有单独模型。`EXTERNAL_TABLES` 去掉这四张表名。`CRMDataSource` 只保留配置校验和空的 `load_documents`，不再引用这些模型。

`CRMAccount`、`CRMOpportunity` 仍映射 `crm_accounts`、`crm_opportunities`，字段收成拜访、周报、今日重点、回写、视图、权限和复盘快照仍读取的列。未映射的列留在外部表里，本服务的查询不再选出。`crm_leads` 不改。

## 3. 这次不改

- 不删除历史向量、图谱、CRM 实体文档或复盘文档。
- 不改拜访、日报、周报、今日重点、回写、拜访指标、待办指标。
- 不改复盘会话的指标、快照、洞察、预测重算和页面查询。
- 不改通用文档和 playbook 文档的索引。

## 4. 测试

`backend/tests/test_crm_entity_index_disabled.py` 覆盖实体与复盘记录都会被检索剔除、两类数据源不再产出文档、每日任务未注册且调用时跳过，以及复盘索引任务调用时跳过。
