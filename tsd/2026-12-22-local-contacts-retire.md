# 技术规格说明书：下线本地联系人

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-22 |
| 变更窗口 | 2026-12-22 |
| 前置说明书 | `tsd/2026-10-10-autoflow-baseline.md` |
| 对应 FSD | `fsd/2026-12-22-local-contacts-retire.md` |
| 关联服务 | backend；消息下游 Aldebaran（不再入队本地联系人事件） |
| 关联功能模块 | `api/routes/contacts.py`、`repositories/local_contact.py`、`models/local_contacts.py`、`permissions/crm_contact_permission_service.py`、`services/aldebaran_service.py`、`core/config.py`、`alembic` |

## 1. 代码落点

- 删除 `backend/app/api/routes/contacts.py`（6 个 `/contacts/local` 接口及客户/联系人权限校验逻辑），并在 `backend/app/api/main.py` 去掉 `contacts` 模块导入与 `include_router` 注册。
- 删除 `backend/app/repositories/local_contact.py`、`backend/app/models/local_contacts.py`。
- 删除 `backend/app/permissions/crm_contact_permission_service.py`（仅被本地联系人接口使用）。
- `backend/app/api/routes/models.py` 删除 `LocalContactCreate`、`LocalContactUpdate`、`LocalContactResponse`。
- `backend/app/services/aldebaran_service.py` 删除 `AldebaranClient.trigger_local_contact_created`，保留 `submit_incoming_message` 及拜访回写相关方法。
- `backend/app/core/config.py` 删除 `ALDEBARAN_CONTACT_CREATED_MESSAGE_TYPE`、`ALDEBARAN_CONTACT_CREATED_ENABLED`，同步删除 `.env.example` 中对应项。
- 删除测试：`backend/tests/test_crm_contact_permission_service.py`、`backend/tests/test_local_contact_account_permission.py`、`backend/tests/test_aldebaran_contact_created.py`。

## 2. 数据表归档迁移

`local_contacts` 不删除，重命名为 `local_contacts_archive`；`upgrade()` 使用 `op.rename_table`，`downgrade()` 反向重命名。

- TiDB：`backend/app/alembic/versions/tidb/e5cfe45daa02_archive_local_contacts_table.py`，`down_revision = 61e4ef00998d`。
- PostgreSQL：`backend/app/alembic/versions/postgresql/2026_12_22_1000-4132098c33be_archive_local_contacts_table.py`，`down_revision = d0df16a1c756`。

历史迁移（创建 `local_contacts` 表及补字段）保持不变。重命名后索引名仍沿用 `idx_local_contacts_*`，随表保留。

## 3. 权限与鉴权

本地联系人原先读取的权限常量（`crm_account_view`、`crm_contact_*`）与 `crm_contact_permission_service` 一并移除，不再有对应接口鉴权入口。`crm_account_scope_translator` 仍被拜访列表 follow-up 等路径复用，保留不动。

## 4. 兼容与风险

- `Settings` 配置 `extra="ignore"`，线上残留的 `ALDEBARAN_CONTACT_CREATED_*` 环境变量不会导致启动报错。
- 外部调用方若仍请求 `/contacts/local*` 会得到 404，部署前确认调用方已切到新服务。
- 归档表只做重命名，历史数据仍在；如需清理需另行评估备份后处理，不在本次发布中删除。

## 5. 这次不改

- 拜访记录表 `crm_sales_visit_records.contact_id` 字段、拜访保存/回写与推送逻辑。
- `crm_account_scope_translator` 及其现有测试（默认别名仍为历史值，调用方显式传参）。
- `local_contacts_archive` 内的历史数据；旧迁移文件不修改。
