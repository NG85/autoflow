# 技术规格说明书：跟进记录导出恢复最多一万条

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-23 |
| 变更窗口 | 2026-12-23 |
| 前置说明书 | `tsd/2026-12-09-visit-list-linked-crm.md` |
| 对应 FSD | `fsd/2026-12-23-visit-export-page-size.md` |
| 关联服务 | backend |
| 关联功能模块 | crm/visit_records |

用户可见行为见对应 FSD。没有新表、迁移或权限。接口路径不变。

## 1. 代码落点

`VisitRecordQueryRequest.page_size` 仍为 `1..500`，继续给 `POST /crm/visit_records/query` 用。

新增 `VisitRecordExportRequest`，继承查询请求的筛选、排序、语言和导出列，只把 `page_size` 上限改成 `10000`。`POST /crm/visit_records/export` 改用这个模型。导出处理仍把 `page_size` 当作最多导出条数，内部按每页 100 条循环查询，超过 10000 时截到 10000。

现有前端导出固定传 `page_size: 10000`。此前该值被查询模型的 `le=500` 拦成 422，导出函数不会执行。

## 2. 这次不改

- 列表查询的分页上限仍是 500。
- 导出列、权限校验、文件名和 Excel 内容拼装不改。
- 前端请求体不改。

## 3. 测试

`backend/tests/test_visit_record_export_columns.py` 覆盖：查询请求拒绝 `page_size=501` 和 `10000`；导出请求接受 `10000` 并保留导出列；导出请求拒绝 `10001`。
