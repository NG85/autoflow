# 技术规格说明书：下线 CRM 列表视图接口

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-04 |
| 变更窗口 | 2026-12-04 |
| 前置说明书 | `tsd/2026-10-10-autoflow-baseline.md` |
| 对应 FSD | `fsd/2026-12-04-crm-views-remove.md` |
| 关联服务 | backend |
| 关联功能模块 | crm/views |

用户可见行为见对应 FSD。没有新表、迁移或权限。

## 1. 代码落点

`build_crm_router` 不再挂载 views 路由。删除 `backend/app/api/routes/crm/views/` 和 `backend/app/crm/view_engine.py`。

`POST /crm/views`、`GET /crm/views/fields`、`GET /crm/views/filter-options` 不再注册。只给这三个接口用的请求和响应模型从 `backend/app/api/routes/crm/models.py` 去掉，包括视图类型、筛选条件、字段元数据，以及列表视图里的客户和商机响应模型。

## 2. 这次不改

- 不改商机查看权限服务及其测试。
- 不改拜访、周报、复盘、回写和客户、商机表模型。
