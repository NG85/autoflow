# 功能规格说明书：拜访推送 legacy 卡片移除任务进展

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-11 |
| 变更窗口 | 2026-12-11 |
| 前置说明书 | `fsd/2026-12-01-visit-card-no-local-fallback.md` |
| 关联服务 | backend；Aldebaran；飞书 / Lark / 钉钉卡片模板 |
| 关联功能模块 | notification、visit_record |

## 1. 哪些结果会变

- 拜访记录推送的 legacy 模板卡片（飞书、Lark、钉钉的完整表单记录人卡、完整表单上级卡与会议链接卡）均切换为去掉「任务进展」区块的新模板，不再展示本次拜访关联的任务状态变更列表。
- 推送回调接口 `POST /notification/push`（`type=visit_record_card`）：
  - 请求体不再声明 `visit_tasks` 字段（过渡期内上游若仍传入，服务端静默忽略，不报 422）。
  - 响应结果不再返回 `task_count` 字段。
- 批次重推拜访卡片时仅沿用修订信息，不再读取或渲染任务列表；历史已落库批次载荷中的 `visit_tasks` 字段静默忽略。
- `recap_lite` 轻量复盘卡、企微 legacy 精简卡、简报群纯文本、日报/周报任务统计与 `sales_task_created` 任务创建提醒均不受影响。

## 2. 上线配置核对

- 若目标环境的数据库 `site_settings` 表中存在手动覆盖的 `visit_record_templates` 配置，需同步更新为新模板 ID（或删除覆盖项回退默认配置），否则仍会命中旧模板。

## 3. 验收

- 飞书 / Lark / 钉钉触发拜访 legacy 卡片推送（完整表单记录人/协同人、完整表单上级/抄送/拜访群、会议链接），卡片均使用新模板且不再展示「任务进展」内容。
- 仅传 `record_id` 调用 `POST /notification/push`（`type=visit_record_card`）正常推送，响应中不含 `task_count`；过渡期携带 `visit_tasks` 调用仍可正常返回成功。
- 失败或部分失败的拜访推送批次（含上线前已保存 `visit_tasks` 的历史批次）执行批次重推正常发送且不报错。
