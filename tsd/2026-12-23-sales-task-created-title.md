# 技术规格说明书：任务创建提醒标题改为「新任务」

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-23 |
| 前置说明书 | `tsd/2026-11-30-im-push-zones.md` |
| 对应 FSD | `fsd/2026-12-23-sales-task-created-title.md` |
| 关联服务 | backend |
| 关联功能模块 | `notification` |

无新表、无数据库迁移、无 HTTP 接口字段变更。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 文案拼装 | `backend/app/api/routes/notification/push_handlers.py` 的 `_build_sales_task_created_message`：首行固定「新任务」，原「{创建人}在{创建时间}帮你创建了{N}个任务：」下移为第二行 |
| 版式拆分 | 不改。`_layout_comment_style_message` 仍取首行作标题、整行链接作按钮、其余进正文 |
| 单测 | `backend/tests/test_comment_notification_applink.py::test_sales_task_created_title_is_new_task` |

## 2. 不改的路径

- `SalesTaskCreatedPushRequest` 字段与 `/notification/push type=sales_task_created` 入口不变。
- `send_sales_task_created_notification` 与三端渲染、演示抄送不变。
- 旧模板卡 `send_sales_task_notification` 无调用方，本次不动。
