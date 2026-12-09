# 技术规格说明书：跟进记录导出会议链接或文件 URL

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-04 |
| 变更窗口 | 2026-12-04 |
| 前置说明书 | `tsd/2026-11-27-visit-related-files.md` |
| 对应 FSD | `fsd/2026-12-04-visit-url-export.md` |
| 关联服务 | backend |
| 关联功能模块 | crm/visit_records |

用户可见行为见对应 FSD。没有新表、迁移或权限。查询已经返回 `visit_url`，导出只补列。

## 1. 代码落点

`VISIT_RECORD_EXPORT_COLUMNS` 把 `visit_url` 放在 `last_modified_time` 之后，作为全量导出的最后一列。列上的默认表头是「飞书妙记/文档链接」。`get_export_headers` 先看 `pick_preferred_push_platform(configured_push_platforms())`：飞书或 Lark 用默认表头（Lark 英文为 Lark Minutes/Document Link）；否则用「会议号/文档链接」（Meeting Number/Document Link）。多个平台同时配置时仍按飞书、Lark、钉钉、企微取第一个。`tenant_push_platform()` 仍只在唯一平台时返回，推送解析不改。

`build_export_row` 写入 `item.visit_url`，空值写成空字符串。`VisitRecordQueryRequest.export_columns` 的可选列说明把 `visit_url` 列在末尾。请求里显式传入的顺序仍保留，不强制放到最后。

导出走现有 `query_visit_records` 的 `VisitRecordResponse`。响应模型已有该字段，来自 `crm_sales_visit_records.visit_url`，不再另查。

## 2. 这次不改

- 不改写 URL，也不生成卡片用的 `visit_url_md`。
- `related_files` 仍不在导出列中。
- 创建、查询、卡片推送和外部回写路径不变。

## 3. 测试

`backend/tests/test_visit_record_export_columns.py` 覆盖空值导出、原文导出、各平台表头、飞书、Lark、钉钉、企微同时配置时的选取顺序，以及默认列顺序的最后一列是 `visit_url`。
