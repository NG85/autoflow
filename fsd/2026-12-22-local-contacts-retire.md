# 功能规格说明书：下线本地联系人

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-22 |
| 变更窗口 | 2026-12-22 |
| 前置说明书 | `fsd/2026-10-10-autoflow-baseline.md`、`fsd/2026-12-04-crm-views-remove.md` |
| 关联服务 | backend；本地联系人逻辑已迁移至其他服务 |
| 关联功能模块 | contacts / local_contacts |

本地联系人维护能力已迁移至其他服务。本服务不再提供本地联系人接口，也不再在联系人创建后向 Aldebaran 入队 `local.contact.saved` 事件。已有 `local_contacts` 数据保留，表归档为 `local_contacts_archive`，不删除历史数据。拜访记录、周报、今日重点、回写、复盘等其他功能保持原行为。

## 1. 不再提供的接口

以下接口从服务中移除，调用时按不存在的路径处理：

- 创建本地联系人：`POST /contacts/local`
- 按条件查询本地联系人：`GET /contacts/local`
- 读取本地联系人详情：`GET /contacts/local/{contact_id}`
- 更新本地联系人：`POST /contacts/local/{contact_id}`
- 删除本地联系人：`DELETE /contacts/local/{contact_id}`
- 按客户查询本地联系人：`GET /contacts/local/customer/{customer_id}`

## 2. 不再触发的事件

创建本地联系人后不再向 Aldebaran 入队 `local.contact.saved` 消息。`ALDEBARAN_CONTACT_CREATED_ENABLED`、`ALDEBARAN_CONTACT_CREATED_MESSAGE_TYPE` 不再生效。

## 3. 数据表归档

- 本服务数据库中的 `local_contacts` 表重命名为 `local_contacts_archive`，表内历史数据保留。
- 新建或升级后的环境不再存在 `local_contacts` 表，也不再读写本地联系人表。
- 回滚迁移会把 `local_contacts_archive` 重命名回 `local_contacts`，数据不丢失。

## 4. 不改的行为

- 拜访记录保存、CRM 拜访回写、拜访记录中的 `contact_id` 字段和历史数据不变。
- 客户、商机、周报、今日重点、回写、复盘、拜访推送和拜访列表鉴权不变。
- 拜访列表等复用的客户范围权限翻译逻辑继续保留。
- 历史迁移文件不改，已下线的其他功能不恢复。

## 5. 验收

- 部署后接口文档中不再出现上述 `/contacts/local` 接口，调用得不到原响应。
- 保存拜访记录、查询客户/商机、周报和今日重点仍正常。
- 数据库中存在 `local_contacts_archive` 表，不存在 `local_contacts` 表，归档表保留原记录。
- 线上残留 `ALDEBARAN_CONTACT_CREATED_*` 环境变量不影响服务启动。
