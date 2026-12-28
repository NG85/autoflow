# 技术规格说明书：拜访记录自定义扩展字段

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-25 |
| 变更窗口 | 2026-12-25 |
| 前置说明书 | `tsd/2026-12-23-visit-export-page-size.md` |
| 对应 FSD | `fsd/2026-12-25-visit-record-extra.md` |
| 关联服务 | backend |
| 关联功能模块 | crm/visit_records |

用户可见行为见对应 FSD。

## 1. 数据

`crm_sales_visit_records.extra` 为可空 JSON 对象。迁移把已有行留空，查询响应的可空字段接受空值。

| 方言 | 迁移 |
| --- | --- |
| TiDB | `f4a8c1e6b209`，基于 `a7c4e2d91b30` |
| PostgreSQL | `a1d5e8c2f047`，基于 `5d8e1f3a6c27` |

模型列在 `CRMSalesVisitRecord.extra`。

## 2. 接口

创建请求 `VisitRecordBase.extra`，简易版和完整版共用。查询响应 `VisitRecordResponse.extra`。

`extra` 由 `Dict[str, Any]` 校验。创建时不接受 JSON 字符串、数组、数字或布尔值。空串按未传处理。查询读库内 JSON 对象；库内若是 JSON 对象字符串则解析后返回，其它非对象按空值返回，不打断列表。

保存走现有 `save_visit_record_to_crm_table`：`model_dump` 后的对象按 JSON 写入。

## 3. 导出和卡片

`VISIT_RECORD_EXPORT_COLUMNS` 不含 `extra`。`build_export_row` 不写这个键。`VisitRecordQueryRequest.export_columns` 的可选列说明也不列它；请求该列时走未知列错误。

`fill_sales_visit_record_fields` 在写入字段映射前 `pop("extra")`。创建推送和从库行重推都走这个函数，卡片模板变量里没有该字段。查询响应不经过这里。

## 4. 这次不改

- 修订接口仍只改跟进日期、跟进方式、跟进记录、下一步计划。
- 外部 CRM 回写仍只使用原来的字段映射，不读 `extra`。
- 相关文件资料、图片附件、评论的读写不改。

## 5. 测试

`backend/tests/test_visit_record_extra.py` 覆盖对象原样保存、拒绝非对象、查询回传、卡片载荷去掉该字段、导出不含该列。
