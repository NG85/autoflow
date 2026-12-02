# 技术规格说明书：推送管理接口冻结

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-02 |
| 变更窗口 | 2026-12-02 |
| 前置说明书 | `tsd/2026-12-02-notification-report-push-policy-retire.md` |
| 对应 FSD | `fsd/2026-12-02-notification-admin-api-freeze.md` |
| 关联服务 | backend |
| 关联功能模块 | notification |

用户可见行为见对应 FSD。没有新表、新迁移、新权限码、新接口，接口行为不变。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 接口说明 | `api/routes/notification.py` 新增 `_doc(summary, permission, errors, **extra)`，33 个管理路由的装饰器展开它：`summary`、`responses`（错误码说明，带权限的接口自动补 403）、`openapi_extra={"x-permission": ...}`。`GET /preview` 加 `deprecated=True`。不加 `response_model`，响应形状以示例快照为准 |
| 示例快照 | `backend/docs/notification-admin-api/examples.json`：`tests/test_notification_admin_api_examples.py` 在 `NotificationWorld` 测试库上用 `TestClient` 按页面顺序真实调用各接口。随机 UUID 按出现顺序换成固定编号，时间换成固定值，超过 3 项的列表只留前 2 项 |
| 接口快照 | `backend/docs/notification-admin-api/openapi.json`：只留 `/notification/` 下除 `/push` 外的路径（摘要、说明、废弃标记、`x-permission`、参数、请求体、响应）和引用到的模型 |
| 交接文档 | `backend/docs/notification-admin-frontend.md` |
| 单测 | `test_examples_match_live_responses` 比对示例；`test_openapi_request_shapes_are_frozen` 比对接口快照，并要求每个操作有摘要、除 `/preferences` 外有 `x-permission`；`test_every_admin_route_has_an_example` 要求每个管理路由至少有一条示例。`UPDATE_NOTIFICATION_API_EXAMPLES=1` 时重写两份快照 |

## 2. 这次不改

- 不改任何路由的处理逻辑、请求模型和响应内容；`GET /preview` 只标废弃，不删除。
- 不为响应补 Pydantic 模型。
- `POST /notification/push` 不进快照。
