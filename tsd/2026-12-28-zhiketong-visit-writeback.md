# 技术规格说明书：拜访记录回写增加直客通模式

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-28 |
| 变更窗口 | 2026-12-28 |
| 前置说明书 | `tsd/2026-12-11-bitable-writeback-retire.md` |
| 对应 FSD | `fsd/2026-12-28-zhiketong-visit-writeback.md` |
| 关联服务 | backend；直客通 CRM 网关 |
| 关联功能模块 | crm_writeback |

用户可见行为见对应 FSD。没有新表、迁移或本仓库对外业务接口。

## 1. 配置与入口

`WritebackMode` 增加 `ZHIKETONG`。定时任务、管理端按时间窗口触发、按 ID 回写，都通过现有 `writeback_mode` / `CRM_WRITEBACK_DEFAULT_MODE` 识别该值。

## 2. 网关调用

`CrmVisitWritebackClient.batch_zhiketong_visit_create` 调用 `POST {CRM_WRITEBACK_API_URL}/crm-http-api/zhiketong/visit-record/batch`。请求体为 `{visit_records, partial_fail}`，`partial_fail` 默认 `true`，空可选字段不传。网关每批 1–20 条；超出时按 20 条切分后依次提交，合并 `created` / `updated` / `failed` / `results`，并把后续批次的 `results[].index` 加上偏移。结果保留 `source_record_id`、`status`、`record_id`（直客通拜访 ID）、`error`、`data`；网关未回 `source_record_id` 时用该条请求的 `record_id` 补上。

请求模型在 `app/models/wb_visit_requests.py`：`ZhiketongVisitContact`、`ZhiketongVisitRecordCreateRequest`、`ZhiketongVisitRecordBatchCreateRequest`。`extra` 为可空 JSON 对象。`collaborative_participants` 为可空字段，对应拜访表同名列，原样放入 `visit_records[]`；值为空时不传。

## 3. 字段映射

`CrmWritebackService.generate_zhiketong_visit_requests`：

| 网关字段 | 来源 |
| --- | --- |
| `record_id` | `record_id`，空则用主键 `id`；同一批去重 |
| `recorder_id` | `oauth_accounts` 中 `provider=wecom` 的 `user_id_in_platform`，其次 `union_id`、`open_id` |
| `collaborative_participants` | 拜访表 `collaborative_participants` 原样传递。库内常见为 TEXT：JSON 数组字符串解析后传递；解析失败则传原字符串；已是数组或对象则直接传递。空值不传。不解析 `ask_id`，不转换成企微用户 ID |
| `followup_object_id` | 跟进对象为 `end_customer` 时的对象 ID；否则回退 `account_id` |
| `visit_communication_date` | 拜访日期 `YYYY-MM-DD` |
| `visit_communication_method` | 拜访方式原样透传，只要求非空 |
| `contacts` | `contacts[]` 中带 `contact_id` 的项，按 ID 去重；否则回退旧字段 `contact_id` / `contact_name` / `contact_position` |
| `opportunity_id` | 拜访商机 ID |
| `extra` | 拜访表 `extra` 原样传递；库内若是 JSON 对象字符串则解析后传递。不拆键、不去重、不补空数组 |
| `field_check_in_id` | 拜访外勤打卡 ID |
| `followup_record` | 跟进记录与下一步计划按行拼接，不加字段前缀：`{followup_record_zh / followup_record / followup_content}` + 换行 + `{next_steps_zh / next_steps}`，缺项省略，最长 4000 |
| `remarks` | 备注，最长 4000 |

当天日期按 `CRM_WRITEBACK_TIMEZONE` 计算。缺必填字段的记录跳过。

`_VISIT_WRITEBACK_SPECS` 注册该模式，走现有 `_run_batch_visit_writeback`。生成结果为空时不调用网关。

## 4. 这次不改

- 其他 `WritebackMode` 的生成、发送和结果统计。
- review 商机回写客户端与开关。
- 拜访表结构、创建校验、导出列和卡片字段。其他回写模式仍不读 `extra`，也不向网关提交 `collaborative_participants`。
- 不调用 `/crm-http-api/write/action_plans_batch_create`、`/crm-http-api/write/blocker_create`。

## 5. 测试

`backend/tests/test_zhiketong_visit_writeback.py` 覆盖字段映射、旧联系人回退、缺必填跳过、extra 与协同参与人原样传递、超长截断、批量 POST 路径、超过 20 条切分、批量结果中的 `source_record_id` / `data`，以及企微用户 ID 解析。
